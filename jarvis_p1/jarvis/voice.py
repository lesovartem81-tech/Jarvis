"""Голосовой движок Jarvis (TTS): Edge TTS (нейросетевой голос) + запасной локальный Windows SAPI.

Всё воспроизведение идёт в отдельном потоке: интерфейс и распознавание не блокируются.
say_async(text, on_start, on_done) — поставить фразу в очередь; stop() — прервать речь.
Ошибки не роняют программу: они уходят в on_error, а при сбое Edge TTS автоматически
включается локальный голос (и Edge не пробуется повторно ещё минуту, чтобы не было задержек).
"""
from __future__ import annotations

import asyncio
import logging
import queue
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("jarvis.voice")


class VoiceEngine:
    def __init__(self, cfg: dict, on_error: Optional[Callable[[str], None]] = None,
                 on_health: Optional[Callable[[str, str, str], None]] = None):
        self.cfg = cfg
        self.on_error = on_error or (lambda _m: None)
        self.on_health = on_health or (lambda _k, _l, _t: None)
        self._q: queue.Queue = queue.Queue()
        self._interrupt = threading.Event()
        self._speaking = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._edge_off_until = 0.0
        self._mixer_ready = False
        self._last_error_at = 0.0
        self._ensure_worker()

    # ── настройки читаются «вживую» ──────────────────────────────────────────
    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    @property
    def mode(self) -> str:
        return str(self.cfg.get("mode", "edge")).lower()

    @property
    def speaking(self) -> bool:
        return self._speaking.is_set()

    @staticmethod
    def _has_cyrillic(text: str) -> bool:
        return bool(re.search(r"[А-Яа-яЁё]", text))

    # ── публичный API ────────────────────────────────────────────────────────
    def say_async(self, text: str, on_start: Optional[Callable[[], None]] = None,
                  on_done: Optional[Callable[[bool], None]] = None) -> None:
        """Озвучить текст в фоне. on_done(ok) вызывается ВСЕГДА (даже при ошибке или выключенном TTS)."""
        text = self._clean(text)
        if not self.enabled or not text:
            if on_done:
                on_done(False)
            return
        self._ensure_worker()
        self._q.put((text, on_start, on_done))

    def speak(self, text: str) -> bool:
        """Синхронно (для совместимости): ждёт окончания речи."""
        ev = threading.Event()
        result = {"ok": False}

        def done(ok):
            result["ok"] = ok
            ev.set()
        self.say_async(text, on_done=done)
        ev.wait(120)
        return result["ok"]

    def stop(self) -> None:
        """Прервать текущую речь и очистить очередь."""
        self._interrupt.set()
        try:
            while True:
                _t, _s, done = self._q.get_nowait()
                if done:
                    done(False)
        except queue.Empty:
            pass
        try:
            import pygame
            if self._mixer_ready:
                pygame.mixer.music.stop()
        except Exception:                                    # noqa: BLE001
            pass

    def shutdown(self) -> None:
        self.stop()
        self._q.put(None)

    # ── рабочий поток ────────────────────────────────────────────────────────
    def _ensure_worker(self):
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="JarvisTTS", daemon=True)
            self._worker.start()

    def _loop(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            text, on_start, on_done = item
            ok = False
            self._interrupt.clear()
            self._speaking.set()
            try:
                if on_start:
                    try:
                        on_start()
                    except Exception:                        # noqa: BLE001
                        log.exception("on_start")
                ok = self._speak(text)
            except Exception as e:                           # noqa: BLE001
                log.exception("TTS")
                self._report(f"Озвучка не сработала: {e}")
            finally:
                self._speaking.clear()
                if on_done:
                    try:
                        on_done(ok)
                    except Exception:                        # noqa: BLE001
                        log.exception("on_done")

    def _report(self, msg: str):
        self.on_health("tts", "err", "ошибка")
        if time.time() - self._last_error_at > 20:           # не заваливаем чат одинаковыми ошибками
            self._last_error_at = time.time()
            self.on_error(msg)

    @staticmethod
    def _clean(text: str) -> str:
        text = re.sub(r"[`*_#>]+", "", str(text or ""))
        text = re.sub(r"https?://\S+", "ссылка", text)
        return re.sub(r"\s+", " ", text).strip()[:600]

    def _speak(self, text: str) -> bool:
        mode = self.mode
        if mode in ("edge", "auto") and time.time() >= self._edge_off_until:
            try:
                ok = self._speak_edge(text)
                self.on_health("tts", "ok", "Edge TTS")
                return ok
            except Exception as e:                           # noqa: BLE001
                log.warning("Edge TTS не сработал: %s", e)
                self._edge_off_until = time.time() + 60
                self.on_health("tts", "warn", "Edge недоступен → локальный")
        if self._interrupt.is_set():
            return False
        try:
            ok = self._speak_local(text)
            self.on_health("tts", "ok", "локальный (SAPI)")
            return ok
        except Exception as e:                               # noqa: BLE001
            log.exception("Локальный TTS")
            self._report(f"Не удалось озвучить ответ: {e}. Проверьте pyttsx3 и голоса Windows "
                         "(Параметры → Время и язык → Речь).")
            return False

    # ── Edge TTS ─────────────────────────────────────────────────────────────
    def _edge_voice(self, text: str) -> str:
        return str(self.cfg.get("ru_voice", "ru-RU-DmitryNeural")) if self._has_cyrillic(text) \
            else str(self.cfg.get("en_voice", "en-GB-RyanNeural"))

    def _edge_rate(self) -> str:
        try:
            r = int(self.cfg.get("rate", 0))
        except (TypeError, ValueError):
            r = 0
        rate = -4 if r == 0 else max(-50, min(50, r))       # 0 = чуть медленнее обычного (солиднее)
        return f"{rate:+d}%"

    def _speak_edge(self, text: str) -> bool:
        import edge_tts

        communicate = edge_tts.Communicate(text, voice=self._edge_voice(text), rate=self._edge_rate(),
                                           volume="+0%", pitch=str(self.cfg.get("pitch", "-2Hz")))
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            path = Path(f.name)
        try:
            async def _save():
                await asyncio.wait_for(communicate.save(str(path)), timeout=12)
            asyncio.run(_save())
            if self._interrupt.is_set():
                return False
            self._play_mp3(path)
            return True
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _play_mp3(self, path: Path) -> None:
        import pygame
        if not self._mixer_ready:
            pygame.mixer.init()
            self._mixer_ready = True
        pygame.mixer.music.set_volume(max(0.0, min(1.0, float(self.cfg.get("volume", 1.0)))))
        pygame.mixer.music.load(str(path))
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy() and not self._interrupt.is_set():
            time.sleep(0.03)
        pygame.mixer.music.stop()
        try:
            pygame.mixer.music.unload()
        except Exception:                                    # noqa: BLE001
            pass

    # ── локальный SAPI (pyttsx3) ─────────────────────────────────────────────
    def _speak_local(self, text: str) -> bool:
        import pyttsx3

        engine = pyttsx3.init()          # новый движок на каждую фразу — надёжнее в отдельном потоке
        try:
            engine.setProperty("rate", int(self.cfg.get("local_rate", 175)))
            engine.setProperty("volume", max(0.0, min(1.0, float(self.cfg.get("volume", 1.0)))))
            self._select_sapi_voice(engine, text)

            def on_word(name, location, length):
                if self._interrupt.is_set():
                    engine.stop()
            engine.connect("started-word", on_word)
            engine.say(text)
            engine.runAndWait()
            return not self._interrupt.is_set()
        finally:
            try:
                engine.stop()
            except Exception:                                # noqa: BLE001
                pass

    def _select_sapi_voice(self, engine, text: str) -> None:
        voices = engine.getProperty("voices") or []
        hint = str(self.cfg.get("local_voice", "")).lower().strip()
        wanted = "russian" if self._has_cyrillic(text) else "english"
        best = None
        for v in voices:
            blob = " ".join(str(getattr(v, x, "")) for x in ("name", "id", "languages")).lower()
            if hint and hint in blob:
                best = v
                break
            if best is None and (wanted in blob or (wanted == "russian" and ("ru-ru" in blob or "ru_ru" in blob
                                                                             or "irina" in blob or "pavel" in blob))):
                best = v
        if best is not None:
            engine.setProperty("voice", best.id)
        elif wanted == "russian" and voices:
            self._report("В Windows не найден русский голос. Добавьте его: Параметры → Время и язык → "
                         "Речь → Добавить голоса, либо используйте Edge TTS (mode = edge).")
