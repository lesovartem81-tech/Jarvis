"""Локальное распознавание речи (Vosk) + wake word «Джарвис» + диагностика микрофона.

Тракт:  микрофон → (sounddevice | PyAudio) → PCM int16 mono 16 кГц → KaldiRecognizer → текст.

Что исправлено по сравнению с v5:
  • ОДИН постоянный KaldiRecognizer на весь поток (раньше он пересоздавался на каждый
    кусок аудио в 0,25 с, поэтому слова не могли собраться и распознавание «молчало»);
  • wake word ищется и в partial-, и в final-результатах, а команда, сказанная в одной
    фразе с «Джарвис», не теряется;
  • во время ответа микрофон «глушится»: аудио читается и выбрасывается, после ответа —
    хвост-пауза и сброс распознавателя (Jarvis не слышит сам себя);
  • микрофон выбирается по имени, частота 16 кГц или родная частота устройства с
    передискретизацией; стерео → моно;
  • модель Vosk ищется автоматически; путь с кириллицей (C:\\Users\\Иван\\…) переносится
    в ASCII-каталог — Kaldi на Windows не открывает такие пути;
  • нечёткий wake word: «джарвис / жарвис / джарвиз / джа рвис / гарвис …»;
  • диагностика run_diagnostics() показывает каждый шаг тракта.
"""
from __future__ import annotations

import array
import difflib
import json
import logging
import os
import queue
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .config import data_dir

log = logging.getLogger("jarvis.stt")

TARGET_RATE = 16000
FILLER_ONLY = {"а", "и", "э", "ну", "ммм", "м", "эм", "ага", "угу", "о", "у", "я"}


class AudioError(Exception):
    """Проблема с микрофоном / аудио-бэкендом."""


class ModelError(Exception):
    """Проблема с моделью Vosk."""


# ─────────────────────────────────────────────────────────────────────────────
#  PCM-утилиты (чистый Python, без numpy)
# ─────────────────────────────────────────────────────────────────────────────
def _pcm(data: bytes) -> array.array:
    a = array.array("h")
    a.frombytes(data[: len(data) - (len(data) % 2)])
    return a


def rms_norm(data: bytes) -> float:
    """Громкость блока 0..1 (RMS / 32768)."""
    a = _pcm(data)
    if not a:
        return 0.0
    return (sum(x * x for x in a) / len(a)) ** 0.5 / 32768.0


def peak_norm(data: bytes) -> float:
    a = _pcm(data)
    return (max(abs(x) for x in a) / 32768.0) if a else 0.0


def downmix_stereo(data: bytes) -> bytes:
    a = _pcm(data)
    out = array.array("h", ((a[i] + a[i + 1]) // 2 for i in range(0, len(a) - 1, 2)))
    return out.tobytes()


def resample(data: bytes, src: int, dst: int = TARGET_RATE) -> bytes:
    """Простая передискретизация int16 mono (усреднение при целом коэффициенте, иначе линейная)."""
    if src == dst:
        return data
    a = _pcm(data)
    if not a:
        return data
    if src % dst == 0:
        f = src // dst
        out = array.array("h", (sum(a[i:i + f]) // f for i in range(0, len(a) - f + 1, f)))
        return out.tobytes()
    n_out = int(len(a) * dst / src)
    step = src / dst
    out = array.array("h", bytes(2 * n_out))
    last = len(a) - 1
    for i in range(n_out):
        pos = i * step
        j = int(pos)
        frac = pos - j
        v0 = a[j]
        v1 = a[j + 1] if j < last else v0
        out[i] = int(v0 + (v1 - v0) * frac)
    return out.tobytes()


# ─────────────────────────────────────────────────────────────────────────────
#  Устройства ввода
# ─────────────────────────────────────────────────────────────────────────────
def list_input_devices() -> list[dict]:
    """Все устройства ввода: [{index, name, hostapi, rate, channels, default, backend}]."""
    devices: list[dict] = []
    try:
        import sounddevice as sd
        apis = sd.query_hostapis()
        try:
            default_idx = sd.query_devices(kind="input")["index"]
        except Exception:                                    # noqa: BLE001
            try:
                default_idx = sd.default.device[0]
            except Exception:                                # noqa: BLE001
                default_idx = -1
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0:
                devices.append({"index": i, "name": d["name"], "hostapi": apis[d["hostapi"]]["name"],
                                "rate": int(d["default_samplerate"]), "channels": d["max_input_channels"],
                                "default": i == default_idx, "backend": "sounddevice"})
        return devices
    except ImportError:
        pass
    except Exception as e:                                   # noqa: BLE001
        log.warning("sounddevice: %s", e)
    try:
        import pyaudio
        pa = pyaudio.PyAudio()
        try:
            try:
                default_idx = pa.get_default_input_device_info()["index"]
            except Exception:                                # noqa: BLE001
                default_idx = -1
            for i in range(pa.get_device_count()):
                d = pa.get_device_info_by_index(i)
                if d.get("maxInputChannels", 0) > 0:
                    api = pa.get_host_api_info_by_index(d["hostApi"])["name"]
                    devices.append({"index": i, "name": d["name"], "hostapi": api,
                                    "rate": int(d["defaultSampleRate"]), "channels": d["maxInputChannels"],
                                    "default": i == default_idx, "backend": "pyaudio"})
        finally:
            pa.terminate()
    except ImportError:
        pass
    except Exception as e:                                   # noqa: BLE001
        log.warning("pyaudio: %s", e)
    return devices


def unique_input_devices(devices: list[dict]) -> list[dict]:
    """Один пункт на микрофон (Windows показывает каждое устройство в 3–4 host API)."""
    seen: dict[str, dict] = {}
    for d in devices:
        key = re.sub(r"[^a-zа-я0-9]", "", d["name"].lower())[:24]
        if key not in seen or (d["default"] and not seen[key]["default"]):
            seen[key] = d
    return list(seen.values())


def resolve_device(setting, devices: list[dict]) -> Optional[dict]:
    """None / 'auto' → устройство по умолчанию; число → индекс; строка → часть имени."""
    if not devices:
        return None
    if setting in (None, "", "auto", "default"):
        return next((d for d in devices if d["default"]), devices[0])
    if isinstance(setting, int) or (isinstance(setting, str) and setting.strip().isdigit()):
        idx = int(setting)
        found = next((d for d in devices if d["index"] == idx), None)
        if found:
            return found
    name = str(setting).casefold().strip()
    prefix = re.sub(r"[^a-zа-я0-9]", "", name)[:20]
    matches = [d for d in devices if name in d["name"].casefold()
               or (prefix and prefix in re.sub(r"[^a-zа-я0-9]", "", d["name"].casefold()))]
    if matches:
        return next((d for d in matches if d["default"]), matches[0])
    return next((d for d in devices if d["default"]), devices[0])


class MicStream:
    """Поток 16 кГц mono int16. Блоки ~100 мс достаются через read()."""

    def __init__(self, device: Optional[dict], block_ms: int = 100):
        self.device = device
        self.block_ms = block_ms
        self.q: queue.Queue = queue.Queue(maxsize=100)
        self.backend = ""
        self.src_rate = TARGET_RATE
        self.channels = 1
        self.overflows = 0
        self._stream = None
        self._pa = None

    # ── открытие ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        errors = []
        for name, fn in (("sounddevice", self._start_sd), ("pyaudio", self._start_pyaudio)):
            try:
                fn()
                return
            except ImportError:
                errors.append(f"{name}: не установлен")
            except Exception as e:                           # noqa: BLE001
                errors.append(f"{name}: {e}")
        raise AudioError("Не удалось открыть микрофон — " + "; ".join(errors) +
                         ". Установите: pip install sounddevice")

    def _attempts(self, native: int, max_ch: int):
        seq = [(TARGET_RATE, 1)]
        if native != TARGET_RATE:
            seq.append((native, 1))
        if max_ch >= 2:
            seq += [(TARGET_RATE, 2)] + ([(native, 2)] if native != TARGET_RATE else [])
        return seq

    def _start_sd(self):
        import sounddevice as sd
        idx = self.device["index"] if self.device and self.device.get("backend") == "sounddevice" else None
        info = sd.query_devices(idx, "input")
        native = int(info["default_samplerate"])
        last: Optional[Exception] = None
        for rate, ch in self._attempts(native, int(info["max_input_channels"])):
            self.src_rate, self.channels = rate, ch
            try:
                st = sd.RawInputStream(samplerate=rate, blocksize=int(rate * self.block_ms / 1000),
                                       device=idx, channels=ch, dtype="int16", callback=self._sd_cb)
                st.start()
                self._stream = st
                self.backend = "sounddevice"
                return
            except Exception as e:                           # noqa: BLE001
                last = e
        raise AudioError(str(last))

    def _start_pyaudio(self):
        import pyaudio
        idx = self.device["index"] if self.device and self.device.get("backend") == "pyaudio" else None
        pa = pyaudio.PyAudio()
        try:
            info = pa.get_device_info_by_index(idx) if idx is not None else pa.get_default_input_device_info()
            native = int(info["defaultSampleRate"])
            last: Optional[Exception] = None
            for rate, ch in self._attempts(native, int(info["maxInputChannels"])):
                self.src_rate, self.channels = rate, ch
                try:
                    st = pa.open(format=pyaudio.paInt16, channels=ch, rate=rate, input=True,
                                 input_device_index=int(info["index"]),
                                 frames_per_buffer=int(rate * self.block_ms / 1000),
                                 stream_callback=self._pa_cb)
                    st.start_stream()
                    self._stream, self._pa = st, pa
                    self.backend = "pyaudio"
                    return
                except Exception as e:                       # noqa: BLE001
                    last = e
            raise AudioError(str(last))
        except Exception:
            pa.terminate()
            raise

    # ── callbacks аудио-потока ───────────────────────────────────────────────
    def _sd_cb(self, indata, frames, time_info, status):
        if status:
            self.overflows += 1
        self._push(bytes(indata))

    def _pa_cb(self, in_data, frame_count, time_info, status):
        import pyaudio
        self._push(in_data)
        return None, pyaudio.paContinue

    def _push(self, data: bytes):
        try:
            if self.channels == 2:
                data = downmix_stereo(data)
            if self.src_rate != TARGET_RATE:
                data = resample(data, self.src_rate, TARGET_RATE)
            try:
                self.q.put_nowait(data)
            except queue.Full:
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    pass
                self.q.put_nowait(data)
        except Exception:                                    # noqa: BLE001
            log.exception("audio callback")

    def read(self, timeout: float = 0.3) -> Optional[bytes]:
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        try:
            if self._stream is not None:
                if self.backend == "sounddevice":
                    self._stream.stop()
                    self._stream.close()
                else:
                    self._stream.stop_stream()
                    self._stream.close()
        except Exception:                                    # noqa: BLE001
            pass
        try:
            if self._pa is not None:
                self._pa.terminate()
        except Exception:                                    # noqa: BLE001
            pass
        self._stream = self._pa = None


# ─────────────────────────────────────────────────────────────────────────────
#  Модель Vosk
# ─────────────────────────────────────────────────────────────────────────────
def _is_model(p: Path) -> bool:
    try:
        return p.is_dir() and (p / "am").is_dir() and ((p / "conf").is_dir() or (p / "graph").is_dir())
    except OSError:
        return False


def _expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(path or "")))) if path else Path()


def find_model(configured: str = "") -> Optional[Path]:
    """Настроенный путь → иначе поиск vosk-model* в папке данных, рядом с программой и в текущей папке."""
    p = _expand(configured)
    if configured and _is_model(p):
        return p
    if configured and p.is_dir():                            # модель могла распаковаться во вложенную папку
        for child in p.iterdir():
            if _is_model(child):
                return child
    roots = [data_dir(), Path.cwd(), Path(__file__).resolve().parent.parent,
             Path(__file__).resolve().parent.parent / "models"]
    if getattr(sys, "frozen", False):
        # Собранный .exe (PyInstaller): __file__ указывает во временную папку
        # распаковки (_MEIPASS), а не туда, где реально лежит .exe — модель, если
        # её положили рядом с программой, нужно искать возле sys.executable.
        exe_dir = Path(sys.executable).resolve().parent
        roots += [exe_dir, exe_dir / "models"]
    found: list[Path] = []
    for root in roots:
        try:
            for child in root.iterdir():
                if child.name.lower().startswith("vosk-model"):
                    if _is_model(child):
                        found.append(child)
                    elif child.is_dir():
                        found += [c for c in child.iterdir() if _is_model(c)]
        except OSError:
            continue
    found.sort(key=lambda m: ("-ru" not in m.name.lower(), "small" in m.name.lower()))
    return found[0] if found else None


def ensure_ascii_path(p: Path) -> Path:
    """Kaldi под Windows не открывает пути с не-ASCII символами — даём безопасный путь."""
    if str(p).isascii():
        return p
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, 1024) and buf.value.isascii():
                return Path(buf.value)
        except Exception:                                    # noqa: BLE001
            pass
        for base in (os.environ.get("ProgramData"), os.environ.get("PUBLIC"), "C:\\"):
            if not base or not str(base).isascii():
                continue
            target = Path(base) / "Jarvis" / "models" / p.name
            try:
                if not _is_model(target):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    log.info("Копирую модель Vosk в ASCII-путь: %s", target)
                    shutil.copytree(p, target, dirs_exist_ok=True)
                return target
            except OSError as e:
                log.warning("Не удалось скопировать модель в %s: %s", target, e)
    return p


_model_lock = threading.Lock()
_model_cache: dict[str, object] = {}


def get_model(path: Path):
    """Загружает (и кэширует) модель Vosk."""
    real = ensure_ascii_path(path)
    key = str(real)
    with _model_lock:
        if key in _model_cache:
            return _model_cache[key], real
        try:
            from vosk import Model, SetLogLevel
        except ImportError as e:
            raise ModelError("Не установлен пакет vosk. Выполните: pip install -U vosk") from e
        SetLogLevel(-1)
        try:
            model = Model(str(real))
        except Exception as e:                               # noqa: BLE001
            raise ModelError(f"Vosk не смог загрузить модель «{real}»: {e}. "
                             "Скачайте модель заново (install_voice.bat).") from e
        _model_cache[key] = model
        return model, real


def word_in_vocab(model, word: str) -> Optional[bool]:
    try:
        return model.vosk_model_find_word(word) >= 0
    except Exception:                                        # noqa: BLE001
        return None


# ─────────────────────────────────────────────────────────────────────────────
#  Wake word
# ─────────────────────────────────────────────────────────────────────────────
def _phon(s: str) -> str:
    s = s.lower().replace("ё", "е")
    for a, b in (("дж", "ж"), ("ч", "ж"), ("з", "с"), ("э", "и"), ("е", "и"), ("г", "ж"), ("я", "а")):
        s = s.replace(a, b)
    return s


def _wake_like(tok: str, targets: list[str]) -> bool:
    if tok in ("jarvis", "jarvice", "jarves", "jervis", "harvis"):
        return True
    if len(tok) < 4:
        return False
    pt = _phon(tok)
    for t in targets:
        if tok == t or difflib.SequenceMatcher(None, pt, _phon(t)).ratio() >= 0.8:
            return True
    return False


def match_wake(text: str, wake: str = "джарвис", aliases=(), max_pos: int = 3) -> tuple[bool, str]:
    """('эй джа рвис открой хром') → (True, 'открой хром'). Склеивает до 3 соседних слов."""
    targets = [w.casefold() for w in [wake, "джарвис", *aliases] if w]
    words = list(re.finditer(r"[a-zA-Zа-яА-ЯёЁ]+", text))
    for i in range(min(len(words), max_pos + 1)):
        for span in (1, 2, 3):
            if i + span > len(words):
                break
            tok = "".join(m.group(0).lower().replace("ё", "е") for m in words[i:i + span])
            if _wake_like(tok, targets):
                rest = text[words[i + span - 1].end():]
                return True, re.sub(r"^[\s,.:;!?\-–—]+", "", rest).strip()
    return False, text.strip()


# ─────────────────────────────────────────────────────────────────────────────
#  Движок распознавания
# ─────────────────────────────────────────────────────────────────────────────
class SpeechEngine:
    """Постоянное прослушивание: ждём «Джарвис» → сессия → команда → микрофон глушится (hold)."""

    def __init__(self, cfg: dict,
                 on_status: Optional[Callable[[str], None]] = None,
                 on_text: Optional[Callable[[str], None]] = None,
                 on_wake: Optional[Callable[[], None]] = None,
                 on_partial: Optional[Callable[[str], None]] = None,
                 on_level: Optional[Callable[[float], None]] = None,
                 on_error: Optional[Callable[[str], None]] = None,
                 on_session_end: Optional[Callable[[], None]] = None,
                 on_heard: Optional[Callable[[str, bool], None]] = None,
                 on_health: Optional[Callable[[str, str, str], None]] = None):
        self.cfg = cfg
        self.on_status = on_status or (lambda _t: None)
        self.on_text = on_text or (lambda _t: None)
        self.on_wake = on_wake or (lambda: None)
        self.on_partial = on_partial or (lambda _t: None)
        self.on_level = on_level or (lambda _x: None)
        self.on_error = on_error or (lambda _m: None)
        self.on_session_end = on_session_end or (lambda: None)
        self.on_heard = on_heard or (lambda _t, _a: None)
        self.on_health = on_health or (lambda _k, _l, _t: None)

        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._held = False
        self._held_since = 0.0
        self._hold_until = 0.0
        self._reset_rec = True
        self._session_until = 0.0
        self.info: dict = {}
        self.model_path: Optional[Path] = None

    # ── настройки (читаются «вживую», поэтому применяются без перезапуска) ────
    @property
    def wake_word(self) -> str:
        raw = str(self.cfg.get("wake_word", "джарвис"))
        words = re.findall(r"[a-zA-Zа-яА-ЯёЁ]+", raw)
        return words[0].casefold() if words else "джарвис"

    @property
    def aliases(self) -> list:
        return list(self.cfg.get("wake_aliases", []))

    def _f(self, key: str, default: float) -> float:
        try:
            return float(self.cfg.get(key, default))
        except (TypeError, ValueError):
            return default

    @property
    def available(self) -> bool:
        self.model_path = find_model(str(self.cfg.get("model_path", "")))
        return self.model_path is not None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def in_session(self) -> bool:
        return time.monotonic() < self._session_until

    # ── управление ───────────────────────────────────────────────────────────
    def start(self) -> bool:
        if self.running:
            return True
        if not self.available:
            self.on_health("vosk", "err", "модель не найдена")
            self.on_error("Модель Vosk не найдена. Запустите install_voice.bat "
                          f"(искал: {self.cfg.get('model_path')})")
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="JarvisSTT", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        self._session_until = 0.0
        t = self._thread
        if t and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None
        self.on_health("mic", "off", "выключен")
        self.on_level(0.0)

    def hold(self, value: bool, tail: Optional[float] = None) -> None:
        """Заглушить микрофон (пока Jarvis думает/говорит). После снятия — хвост-пауза."""
        with self._lock:
            if value:
                self._held = True
                self._held_since = time.monotonic()
                self._reset_rec = True
            else:
                self._held = False
                t = self._f("tail_sec", 0.7) if tail is None else tail
                self._hold_until = time.monotonic() + max(0.0, t)
                self._reset_rec = True

    def open_session(self, timeout: Optional[float] = None) -> None:
        """Слушать команду без слова «Джарвис» (кнопка микрофона, подтверждение «да/нет»)."""
        t = self._f("listen_timeout", 8.0) if timeout is None else timeout
        with self._lock:
            self._session_until = time.monotonic() + t
            self._reset_rec = True

    def close_session(self) -> None:
        self._session_until = 0.0

    # ── основной цикл ────────────────────────────────────────────────────────
    def _run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            try:
                self.on_health("vosk", "warn", "загрузка модели…")
                self.on_status("Загрузка модели Vosk…")
                model, real = get_model(self.model_path or find_model(str(self.cfg.get("model_path", ""))))
                self._report_model(model, real)
                self._stream_loop(model)
                failures = 0
            except ModelError as e:
                self.on_health("vosk", "err", "ошибка модели")
                self.on_error(str(e))
                break
            except AudioError as e:
                failures += 1
                self.on_health("mic", "err", "нет доступа")
                self.on_error(str(e))
            except Exception as e:                           # noqa: BLE001
                failures += 1
                log.exception("STT")
                self.on_health("mic", "err", "сбой")
                self.on_error(f"Сбой распознавания: {e}")
            if self._stop.is_set():
                break
            if failures >= 5:
                self.on_error("Голосовой режим остановлен после нескольких сбоев. Откройте «Диагностику».")
                break
            if failures:
                self._stop.wait(min(8.0, 1.5 * failures))     # пауза перед повторным открытием
        self.on_health("mic", "off", "выключен")
        self.on_level(0.0)
        self.on_status("Голос остановлен")

    def _report_model(self, model, real: Path) -> None:
        self.info["model"] = real.name
        self.on_health("vosk", "ok", real.name)
        ok = word_in_vocab(model, self.wake_word)
        self.info["wake_in_vocab"] = ok
        if ok is False:
            log.info("Слова «%s» нет в словаре модели — использую нечёткий поиск", self.wake_word)

    def _new_rec(self, model):
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(model, TARGET_RATE)
        try:
            rec.SetMaxAlternatives(0)
            rec.SetWords(False)
        except Exception:                                    # noqa: BLE001
            pass
        return rec

    def _stream_loop(self, model) -> None:
        devices = list_input_devices()
        dev = resolve_device(self.cfg.get("input_device"), devices)
        mic = MicStream(dev, block_ms=int(self._f("block_ms", 100)))
        mic.start()
        name = dev["name"] if dev else "по умолчанию"
        self.info.update(device=name, backend=mic.backend, src_rate=mic.src_rate, channels=mic.channels)
        self.on_health("mic", "ok", name)
        log.info("Микрофон: %s (%s, %d Гц, %d кан.)", name, mic.backend, mic.src_rate, mic.channels)
        self.on_status("Слушаю • жду «Джарвис»")

        rec = self._new_rec(model)
        wake_fired = False
        last_partial = ""
        partial_since = 0.0
        last_audio = time.monotonic()
        last_level_emit = 0.0
        dead_since = time.monotonic()
        dead_peak = 0.0
        dead_warned = False
        was_in_session = False
        try:
            while not self._stop.is_set():
                chunk = mic.read(0.3)
                now = time.monotonic()
                if chunk is None:
                    if now - last_audio > 4.0:
                        raise AudioError("Микрофон перестал отдавать звук (отключён или занят другой программой).")
                    continue
                last_audio = now

                level = rms_norm(chunk)
                if now - last_level_emit > 0.05:
                    last_level_emit = now
                    self.on_level(min(1.0, level * 6.0))

                # ── мёртвый канал vs обычная тишина ──────────────────────────
                # Рабочий микрофон, даже когда никто не говорит, всегда даёт
                # небольшой собственный шум (тепловой шум усилителя, наводки),
                # поэтому пик по блоку почти никогда не бывает ровно нулевым.
                # Отсутствие звука «в ноль» много секунд подряд означает не
                # тишину в комнате, а то, что канал реально не отдаёт сигнал —
                # не тот микрофон выбран, он выключен/замьючен в Windows или
                # заблокирован в конфиденциальности. Поэтому предупреждаем
                # только по пику и только один раз за сессию, чтобы не пугать
                # пользователя, когда он просто молчит, ожидая «Джарвис».
                pk = peak_norm(chunk)
                if pk > 0.0006:
                    dead_since, dead_peak = now, 0.0
                else:
                    dead_peak = max(dead_peak, pk)
                    if not dead_warned and now - dead_since > 20.0:
                        dead_warned = True
                        self.on_health("mic", "warn", "нет сигнала — проверьте микрофон")
                        self.on_error("Микрофон не даёт сигнала совсем (не путать с тишиной в комнате — "
                                      "это про полное отсутствие звука на входе). Проверьте выбор "
                                      "устройства в «Настройках», что он не отключён/не замьючен в "
                                      "Windows, и разрешение в «Параметры → Конфиденциальность → "
                                      "Микрофон».")

                # ── глушение: пока Jarvis думает / говорит ──────────────────
                with self._lock:
                    held = self._held or now < self._hold_until
                    if self._held and now - self._held_since > 120:      # страховка от «залипания»
                        self._held = held = False
                    need_reset = self._reset_rec
                    if held:
                        self._reset_rec = True
                if held:
                    wake_fired, last_partial = False, ""
                    continue
                if need_reset:
                    rec = self._new_rec(model)
                    with self._lock:
                        self._reset_rec = False
                    wake_fired, last_partial = False, ""

                # ── конец сессии по таймауту ────────────────────────────────
                sess = now < self._session_until
                if was_in_session and not sess:
                    self.on_status("Слушаю • жду «Джарвис»")
                    self.on_session_end()
                was_in_session = sess

                # ── распознавание ───────────────────────────────────────────
                if rec.AcceptWaveform(chunk):
                    text = self._json(rec.Result(), "text")
                    wake_fired = self._on_final(text, wake_fired)
                    last_partial, partial_since = "", 0.0
                else:
                    part = self._json(rec.PartialResult(), "partial")
                    if part:
                        partial_since = partial_since or now
                        if part != last_partial:
                            last_partial = part
                            self.on_partial(part)
                        if not sess and not wake_fired:
                            found, _rest = match_wake(part, self.wake_word, self.aliases)
                            if found:
                                wake_fired = True
                                self._begin_session(fire_wake=True)
                        if now - partial_since > 12.0:                    # затянувшийся шум
                            wake_fired = self._on_final(self._json(rec.FinalResult(), "text"), wake_fired)
                            last_partial, partial_since = "", 0.0
                    else:
                        partial_since = 0.0
        finally:
            mic.close()

    # ── разбор результатов ───────────────────────────────────────────────────
    @staticmethod
    def _json(raw: str, key: str) -> str:
        try:
            return str(json.loads(raw).get(key, "")).strip()
        except Exception:                                    # noqa: BLE001
            return ""

    def _begin_session(self, fire_wake: bool) -> None:
        with self._lock:
            self._session_until = time.monotonic() + self._f("listen_timeout", 8.0)
        self.on_status("Активен • говорите")
        if fire_wake:
            try:
                self.on_wake()
            except Exception:                                # noqa: BLE001
                log.exception("on_wake")

    def _on_final(self, text: str, wake_fired: bool) -> bool:
        """Обрабатывает законченную фразу. Возвращает новое значение wake_fired (всегда False)."""
        text = text.strip()
        self.on_partial("")
        if not text:
            return False
        in_session = self.in_session
        found, rest = match_wake(text, self.wake_word, self.aliases)
        if found:
            if not in_session:
                self._begin_session(fire_wake=not wake_fired)
            cmd = rest
        elif in_session:
            cmd = text
        else:
            self.on_heard(text, False)                       # чужая речь без «Джарвис»
            return False
        cmd = cmd.strip()
        if not cmd or cmd.lower() in FILLER_ONLY or (len(cmd) < 2):
            if found:                                        # «Джарвис…» без команды — ждём команду
                with self._lock:
                    self._session_until = time.monotonic() + self._f("listen_timeout", 8.0)
            return False
        self.on_heard(cmd, True)
        with self._lock:                                     # сами глушим микрофон до конца ответа
            self._session_until = 0.0
            self._held = True
            self._held_since = time.monotonic()
            self._reset_rec = True
        try:
            self.on_text(cmd)
        except Exception:                                    # noqa: BLE001
            log.exception("on_text")
            self.hold(False, 0.2)
        return False


# ─────────────────────────────────────────────────────────────────────────────
#  Диагностика всего тракта
# ─────────────────────────────────────────────────────────────────────────────
def run_diagnostics(cfg: dict, log_fn: Callable[[str, str], None], seconds: float = 7.0,
                    on_level: Optional[Callable[[float], None]] = None,
                    stop_evt: Optional[threading.Event] = None) -> bool:
    """Проверяет: пакеты → модель → устройства → открытие потока → уровень → Vosk (partial/final).

    log_fn(kind, text): kind ∈ info | ok | warn | err | step. Возвращает True, если фраза распознана.
    """
    stop_evt = stop_evt or threading.Event()
    problems: list[str] = []

    def step(t):
        log_fn("step", t)

    step("1. Пакеты и Python")
    log_fn("info", f"Python {sys.version.split()[0]} • {sys.platform}")
    try:
        from importlib.metadata import version
    except ImportError:                                      # pragma: no cover
        version = lambda n: "?"                              # noqa: E731
    for pkg in ("vosk", "sounddevice", "pyaudio"):
        try:
            log_fn("ok", f"{pkg} {version(pkg)}")
        except Exception:                                    # noqa: BLE001
            level = "warn" if pkg == "pyaudio" else "err"
            log_fn(level, f"{pkg}: не установлен" + (" (нужен sounddevice ИЛИ pyaudio)" if pkg != "vosk" else ""))
            if pkg == "vosk":
                problems.append("vosk")
    if "vosk" in problems:
        log_fn("err", "Выполните: pip install -U vosk sounddevice   (или install_voice.bat)")
        return False

    step("2. Модель Vosk")
    path = find_model(str(cfg.get("model_path", "")))
    if not path:
        log_fn("err", f"Модель не найдена (искал: {cfg.get('model_path')}). Запустите install_voice.bat")
        return False
    log_fn("ok", f"Найдена: {path}")
    if not str(path).isascii():
        log_fn("warn", "В пути есть не-ASCII символы — Kaldi их не открывает, использую ASCII-копию.")
    if "ru" not in path.name.lower():
        log_fn("warn", "В названии модели нет «ru» — убедитесь, что это РУССКАЯ модель.")
    t0 = time.time()
    try:
        model, real = get_model(path)
    except ModelError as e:
        log_fn("err", str(e))
        return False
    log_fn("ok", f"Модель загружена за {time.time() - t0:.1f} с ({real})")
    wake = str(cfg.get("wake_word", "джарвис")).casefold()
    inv = word_in_vocab(model, wake)
    if inv is True:
        log_fn("ok", f"Слово «{wake}» есть в словаре модели")
    elif inv is False:
        log_fn("warn", f"Слова «{wake}» нет в словаре модели — Vosk будет писать его похоже "
                       "(«джа рвис», «гарвис»). Включён нечёткий поиск, это нормально.")

    step("3. Микрофоны")
    devices = list_input_devices()
    if not devices:
        log_fn("err", "Устройства ввода не найдены. Проверьте, что микрофон подключён и разрешён в "
                      "«Параметры → Конфиденциальность → Микрофон».")
        return False
    dev = resolve_device(cfg.get("input_device"), devices)
    for d in unique_input_devices(devices):
        mark = "→" if dev and d["name"][:20] == dev["name"][:20] else " "
        log_fn("info", f"{mark} [{d['index']}] {d['name']} • {d['hostapi']} • {d['rate']} Гц"
                       + ("  (по умолчанию)" if d["default"] else ""))
    log_fn("ok", f"Выбран: {dev['name'] if dev else 'по умолчанию'}")

    step("4. Открытие потока")
    mic = MicStream(dev)
    try:
        mic.start()
    except AudioError as e:
        log_fn("err", str(e))
        log_fn("info", "Закройте программы, которые могут занимать микрофон, или выберите другое устройство.")
        return False
    log_fn("ok", f"{mic.backend}: {mic.src_rate} Гц, каналов: {mic.channels}"
                 + ("" if mic.src_rate == TARGET_RATE else f" → передискретизация в {TARGET_RATE} Гц"))

    step(f"5. Говорите {seconds:.0f} с: «Джарвис, открой калькулятор»")
    rec = SpeechEngine(cfg)._new_rec(model)
    peak = 0.0
    total_rms, blocks = 0.0, 0
    partials: list[str] = []
    finals: list[str] = []
    t_end = time.time() + seconds
    last_second = time.time()
    sec_peak = 0.0
    try:
        while time.time() < t_end and not stop_evt.is_set():
            chunk = mic.read(0.4)
            if chunk is None:
                continue
            lv = rms_norm(chunk)
            peak = max(peak, peak_norm(chunk))
            sec_peak = max(sec_peak, lv)
            total_rms += lv
            blocks += 1
            if on_level:
                on_level(min(1.0, lv * 6))
            if rec.AcceptWaveform(chunk):
                t = SpeechEngine._json(rec.Result(), "text")
                if t:
                    finals.append(t)
                    log_fn("ok", f"final: «{t}»")
            else:
                p = SpeechEngine._json(rec.PartialResult(), "partial")
                if p and (not partials or partials[-1] != p):
                    partials.append(p)
                    log_fn("info", f"partial: {p}")
            if time.time() - last_second >= 1.0:
                bar = "█" * int(min(1.0, sec_peak * 6) * 20)
                log_fn("info", f"уровень {sec_peak * 100:4.1f}%  {bar}")
                last_second, sec_peak = time.time(), 0.0
        last = SpeechEngine._json(rec.FinalResult(), "text")
        if last:
            finals.append(last)
            log_fn("ok", f"final: «{last}»")
    finally:
        mic.close()
        if on_level:
            on_level(0.0)

    step("6. Итог")
    avg = total_rms / blocks if blocks else 0.0
    if blocks == 0:
        log_fn("err", "Аудио-блоки не приходили — устройство открылось, но данных нет.")
        return False
    log_fn("info", f"Пик {peak * 100:.1f}% • средний уровень {avg * 100:.2f}% • блоков {blocks}")
    if peak < 0.01:
        log_fn("err", "Микрофон молчит (пик < 1%). Выберите другое устройство в «Настройках», поднимите "
                      "громкость микрофона в Windows и проверьте разрешение доступа к микрофону.")
        return False
    if peak < 0.05:
        log_fn("warn", "Сигнал очень тихий. Поднимите усиление микрофона или говорите ближе.")
    if peak > 0.98:
        log_fn("warn", "Сигнал клиппится (перегруз). Уменьшите усиление микрофона.")
    text = " ".join(finals).strip()
    if not text:
        if partials:
            log_fn("warn", f"Финальной фразы нет, но были partial: «{partials[-1]}». Говорите чётче и "
                           "делайте паузу в конце фразы.")
        else:
            log_fn("err", "Звук есть, но Vosk ничего не распознал. Проверьте, что модель именно русская, "
                          "и попробуйте говорить ближе и громче.")
        return False
    found, rest = match_wake(text, wake, list(cfg.get("wake_aliases", [])))
    if found:
        log_fn("ok", f"Wake word найден. Команда: «{rest or '—'}»")
    else:
        log_fn("warn", f"Распознано: «{text}», но «{wake}» не услышан. Скажите слово-активатор в начале "
                       "фразы или добавьте вариант написания в config.json → stt.wake_aliases.")
    log_fn("ok", "Тракт микрофон → Vosk работает.")
    return True
