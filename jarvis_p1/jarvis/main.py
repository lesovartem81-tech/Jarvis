"""Точка входа Jarvis: GUI (Tkinter) + локальный Ollama + Vosk + голосовой режим.

Потоки:  GUI (главный) │ STT (Vosk) │ команды (ThreadPool) │ TTS │ монитор (Ollama, активное окно)
         │ горячая клавиша │ иконка в трее (если установлен pystray).
Общение между потоками — только через потокобезопасные вызовы JarvisUI (очередь → главный поток).

Цикл Voice Mode:
  «Джарвис» → LISTENING → команда → THINKING → действие → SPEAKING (микрофон глушится) → ожидание.

Поведение «настоящего приложения»:
  • крестик у окна сворачивает JARVIS в трей (если трей доступен), а не завершает программу —
    полностью выйти можно только через «Выход» в меню трея;
  • глобальная горячая клавиша (по умолчанию Win+J) вызывает окно из любого места Windows;
  • при повторном запуске показывается сообщение «уже запущен» вместо второй копии процесса.
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from . import tools, winapi
from .apps import AppIndex
from .config import Config, data_dir
from .hotkey import GlobalHotkey
from .llm import LLMError, OllamaClient
from .nlp import normalize
from .reply import Reply
from .router import Router
from .stt import SpeechEngine, find_model, list_input_devices, run_diagnostics, unique_input_devices
from .tray import TrayIcon
from .voice import VoiceEngine

log = logging.getLogger("jarvis.app")


def _configure_logging(debug: bool = False) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    try:
        fh = logging.handlers.RotatingFileHandler(data_dir() / "jarvis.log", maxBytes=1_000_000,
                                                  backupCount=2, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass


def build_router(cfg: Config) -> Router:
    apps = AppIndex()
    tools.STATE.apps = apps
    tools.STATE.user_aliases = {normalize(k): v for k, v in cfg["aliases"].items()}
    apps.refresh_async()
    llm = OllamaClient(cfg["ollama"]) if cfg["ollama"].get("enabled", True) else None
    return Router(cfg, llm=llm)


class JarvisApp:
    def __init__(self, root, cfg: Config, start_hidden: bool = False):
        from .ui import JarvisUI
        self.root, self.cfg = root, cfg
        self.router = build_router(cfg)
        self.router.on_model_change = self._on_model_changed
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="jarvis-cmd")
        self._state = "IDLE"
        self._voice_mode = False
        self._oneshot = False
        self._last_ext = 0
        self._ollama_state = ""
        self._warmed = False
        self._stop_bg = threading.Event()
        self._quitting = False
        self._hide_notified = False
        self.tray: Optional[TrayIcon] = None
        self.hotkey = GlobalHotkey()

        self.ui = JarvisUI(root, cfg, {
            "send": lambda t: self._submit(t, voice=False),
            "toggle_voice": self.toggle_voice,
            "mic": self.mic_click,
            "stop_speaking": lambda: self.voice.stop(),
            "settings_saved": self.settings_saved,
            "diagnostics": self.run_diag,
            "ollama_models": self._ollama_models,
            "switch_model": self.switch_model,
            "close": self.close,
        })
        self.voice = VoiceEngine(cfg["tts"], on_error=self._sys_error, on_health=self.ui.set_health)
        self.stt = SpeechEngine(
            cfg["stt"], on_status=lambda t: log.debug("STT: %s", t), on_text=self._on_voice_text,
            on_wake=self._on_wake, on_partial=self.ui.set_partial, on_level=self.ui.set_level,
            on_error=self._sys_error, on_session_end=self._on_session_end, on_heard=self.ui.set_heard,
            on_health=self.ui.set_health)

        tools.hooks.notify = self._notify
        tools.hooks.prep_input = self._prep_input
        tools.hooks.target = lambda: self._last_ext

        self._set_state("IDLE", "голос выключен")
        self.ui.set_health("tts", "ok" if cfg["tts"].get("enabled", True) else "off",
                           str(cfg["tts"].get("mode", "edge")))
        self.ui.set_health("mic", "off", "выключен")
        self.ui.set_health("vosk", "ok" if self.stt.available else "err",
                           self.stt.model_path.name if self.stt.model_path else "модель не найдена")
        threading.Thread(target=self._monitor, name="JarvisMonitor", daemon=True).start()
        if cfg.data.get("voice_mode") and cfg["stt"].get("enabled", True):
            root.after(700, lambda: self._enable_voice_from_startup())

        self._setup_tray_and_hotkey()
        if start_hidden:
            if self.tray and self.tray.running:
                root.withdraw()
            else:
                log.warning("Запуск в фоне запрошен, но трей недоступен — показываю окно, "
                           "иначе программу будет нечем открыть.")

    # ── состояние ────────────────────────────────────────────────────────────
    def _set_state(self, state: str, sub: str = "") -> None:
        self._state = state
        self.ui.set_state(state, sub)

    def _idle_sub(self) -> str:
        return f"жду «{self.stt.wake_word.capitalize()}»" if self._voice_mode else "готов к командам"

    def _idle(self) -> None:
        self._set_state("IDLE", self._idle_sub())

    def _sys_error(self, msg: str) -> None:
        log.error("%s", msg)
        self.ui.show_error(msg)
        if self._state in ("IDLE", "LISTENING", "ERROR"):
            self._set_state("ERROR", msg[:44])
            threading.Timer(4.0, self._recover).start()

    def _recover(self) -> None:
        if self._state == "ERROR":
            self._idle()

    # ── Voice Mode ───────────────────────────────────────────────────────────
    def _enable_voice_from_startup(self) -> None:
        self.ui.set_voice_mode(True)
        self.toggle_voice(True)

    def toggle_voice(self, on: bool) -> None:
        self._voice_mode = on
        self.cfg["voice_mode"] = on
        self.cfg.save()
        if on:
            if not self.cfg["stt"].get("enabled", True):
                self._sys_error("Распознавание речи выключено в config.json (stt.enabled).")
                on = self._voice_mode = False
            elif not self.stt.start():
                on = self._voice_mode = False
            if not on:
                self.ui.set_voice_mode(False)
                self.cfg["voice_mode"] = False
                self._set_state("IDLE", "голос выключен")
                return
            self._oneshot = False
            self._idle()
            self.ui.add_message("СИСТЕМА", f"Voice Mode включён. Скажите «{self.stt.wake_word.capitalize()}» "
                                           "и команду.", "system")
        else:
            threading.Thread(target=self._stop_stt, daemon=True).start()
            self._set_state("IDLE", "голос выключен")

    def _stop_stt(self) -> None:
        self.stt.stop()
        self.ui.set_partial("")

    def mic_click(self) -> None:
        st = self._state
        if st == "SPEAKING":
            self.voice.stop()
            return
        if st == "THINKING":
            return
        if st == "LISTENING" and self.stt.in_session:
            self.stt.close_session()
            self._on_session_end()
            return
        if not self.cfg["stt"].get("enabled", True):
            self._sys_error("Распознавание речи выключено в config.json (stt.enabled).")
            return
        extra = 0.0
        if not self.stt.running:
            if not self.stt.start():
                return
            self._oneshot = not self._voice_mode
            extra = 6.0                                       # время на загрузку модели
        self.stt.open_session(float(self.cfg["stt"].get("listen_timeout", 8.0)) + extra)
        self._set_state("LISTENING", "говорите команду")

    def _on_wake(self) -> None:                               # поток STT
        if self._state in ("THINKING", "SPEAKING"):
            return
        self._set_state("LISTENING", "говорите…")
        if self.cfg["stt"].get("beep") and winapi.IS_WIN:
            threading.Thread(target=self._beep, daemon=True).start()

    @staticmethod
    def _beep() -> None:
        try:
            import winsound
            winsound.Beep(1046, 60)
        except Exception:                                     # noqa: BLE001
            pass

    def _on_session_end(self) -> None:                        # поток STT / GUI
        if self._state == "LISTENING":
            if self._oneshot and not self._voice_mode:
                self._oneshot = False
                threading.Thread(target=self._stop_stt, daemon=True).start()
            self._idle()

    # ── команды ──────────────────────────────────────────────────────────────
    def _on_voice_text(self, text: str) -> None:              # поток STT
        self._submit(text, voice=True)

    def _submit(self, text: str, voice: bool) -> None:
        text = text.strip()
        if not text:
            return
        self.ui.add_message("ВЫ", text, "you", voice=voice)
        self._set_state("THINKING", "обрабатываю команду")
        if self.stt.running:
            self.stt.hold(True)
        self.pool.submit(self._work, text, voice)

    def _work(self, text: str, voice: bool) -> None:          # поток команд
        try:
            reply = self.router.handle(text)
        except Exception as e:                                # noqa: BLE001
            log.exception("Ошибка обработки команды")
            reply = Reply(f"Внутренняя ошибка: {e}", ok=False)
        try:
            self._present(reply, voice)
        except Exception:                                     # noqa: BLE001
            log.exception("present")
            self._after(reply, voice)

    def _present(self, reply: Reply, voice: bool) -> None:
        self.ui.add_message("JARVIS", reply.text or "Готово.", "jarvis" if reply.ok else "error",
                            lines=reply.lines)
        speak = bool(reply.text) and not reply.silent and self.cfg["tts"].get("enabled", True) \
            and (voice or self.cfg["speak"])
        if speak:
            self._set_state("SPEAKING", "озвучиваю ответ")
            self.voice.say_async(reply.text, on_done=lambda _ok: self._after(reply, voice))
        else:
            self._after(reply, voice)

    def _after(self, reply: Reply, voice: bool) -> None:      # поток TTS / команд
        pending = reply.confirm or bool(getattr(self.router, "pending", None))
        stt_cfg = self.cfg["stt"]
        if self.stt.running:
            self.stt.hold(False)                              # снимаем глушение + хвост-пауза
            if pending:
                self.stt.open_session(float(stt_cfg.get("confirm_timeout", 8.0)))
                self._set_state("LISTENING", "жду «да» или «нет»")
                return
            follow = float(stt_cfg.get("follow_up_sec", 0) or 0)
            if voice and follow > 0:
                self.stt.open_session(follow)
                self._set_state("LISTENING", "слушаю продолжение")
                return
            if self._oneshot and not self._voice_mode:
                self._oneshot = False
                self._stop_stt()
        self._idle()

    # ── подсказки для инструментов ───────────────────────────────────────────
    def _notify(self, text: str) -> None:                     # таймеры и т. п.
        self.ui.add_message("ТАЙМЕР", text, "system")
        if self.cfg["tts"].get("enabled", True):
            if self.stt.running:
                self.stt.hold(True)
            self.voice.say_async(text, on_done=lambda _ok: self.stt.hold(False) if self.stt.running else None)

    def _prep_input(self) -> None:
        """Перед вводом текста / нажатием клавиш возвращаем фокус в окно, из которого пришла команда."""
        if not winapi.IS_WIN:
            return
        try:
            h = self._last_ext
            if h and winapi.is_window(h) and winapi.foreground() != h:
                winapi.activate(h)
                time.sleep(0.25)
        except Exception:                                     # noqa: BLE001
            log.debug("prep_input", exc_info=True)

    # ── трей, горячая клавиша, автозапуск ────────────────────────────────────
    def _setup_tray_and_hotkey(self) -> None:
        self.tray = TrayIcon(
            on_show=lambda: self.ui.post(self._show_window),
            on_settings=lambda: self.ui.post(self.ui._open_settings),
            on_diag=lambda: self.ui.post(self.ui._open_diag),
            on_quit=lambda: self.ui.post(self.request_quit),
            get_autostart=lambda: winapi.is_autostart() if winapi.IS_WIN else False,
            set_autostart=self._set_autostart,
        )
        if self.tray.start():
            log.info("Иконка в трее запущена")
            self.root.protocol("WM_DELETE_WINDOW", self._hide_window)
            self.ui.set_quick_buttons_visible(False)
        else:
            log.info("Трей недоступен (pip install pystray pillow) — крестик завершает программу, "
                     "«Диагностика» и «Настройки» остаются кнопками в окне")
            self.ui.set_quick_buttons_visible(True)

        spec = str(self.cfg.data.get("hotkey") or "").strip()
        if spec:
            if self.hotkey.start(spec, lambda: self.ui.post(self._hotkey_pressed)):
                log.info("Горячая клавиша %s зарегистрирована", spec)
            elif winapi.IS_WIN:
                log.info("Горячая клавиша %s недоступна — возможно, занята другой программой", spec)

    def _hide_window(self) -> None:
        try:
            self.cfg.data.setdefault("ui", {})["geometry"] = self.root.geometry().split("+")[0]
            self.cfg.save()
        except Exception:                                     # noqa: BLE001
            log.debug("save geometry", exc_info=True)
        self.root.withdraw()
        if self.tray and not self._hide_notified:
            self._hide_notified = True
            self.tray.notify("JARVIS", f"Свёрнут в трей. Значок или {self.cfg.data.get('hotkey', 'Win+J')} "
                                       "снова его откроют.")

    def _show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(150, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        try:
            self.ui.entry.focus_set()
        except Exception:                                     # noqa: BLE001
            pass

    def _hotkey_pressed(self) -> None:
        """Win+J из любого окна: если JARVIS свёрнут — показать и сразу открыть прослушивание;
        если уже на экране и в фокусе — свернуть обратно (когда есть трей, куда сворачивать)."""
        visible = bool(self.root.winfo_viewable())
        focused = visible and bool(self.root.focus_displayof())
        if not visible:
            self._show_window()
            if self.cfg["stt"].get("enabled", True):
                self.root.after(200, self.mic_click)
            return
        if focused and self.tray and self.tray.running:
            self._hide_window()
        else:
            self._show_window()

    def _set_autostart(self, value: bool) -> None:
        try:
            winapi.set_autostart(value, _autostart_command())
            self.ui.add_message("СИСТЕМА", "Автозапуск с Windows включён." if value else
                                "Автозапуск с Windows выключен.", "system")
        except Exception as e:                                # noqa: BLE001
            log.exception("autostart")
            self.ui.show_error(f"Не удалось изменить автозапуск: {e}")
        if self.tray:
            self.tray.refresh()

    def request_quit(self) -> None:
        """Единственный путь к полному выходу, когда трей активен — пункт «Выход» в его меню."""
        if self._quitting:
            return
        self._quitting = True
        self.close()
        self.root.destroy()

    # ── фоновый монитор: активное окно + Ollama ──────────────────────────────
    def _monitor(self) -> None:
        tick = 0
        while not self._stop_bg.wait(0.4):
            try:
                self._track_window()
                if tick % 15 == 0:
                    self._check_ollama()
            except Exception:                                 # noqa: BLE001
                log.debug("monitor", exc_info=True)
            tick += 1

    def _track_window(self) -> None:
        if not winapi.IS_WIN:
            return
        h = winapi.foreground()
        if h and winapi.window_pid(h) != os.getpid() and winapi.window_class(h) not in winapi.PROTECTED_CLASSES:
            self._last_ext = h

    def _ollama_models(self) -> list:
        return self.router.llm.models() if self.router.llm else []

    def _on_model_changed(self, name: str) -> None:
        """Router вызывает это сразу после смены модели (из текстовой/голосовой команды или из UI)."""
        self._warmed = False
        self._ollama_state = ""
        self.ui.set_health("model", "warn", f"{name} • прогреваю…")
        threading.Thread(target=self._check_ollama, daemon=True).start()

    def switch_model(self, name: str) -> None:
        """Быстрый выбор модели кликом по индикатору «Модель» в боковой панели."""
        self._set_state("THINKING", "переключаю модель")
        self.pool.submit(self._switch_model_work, name)

    def _switch_model_work(self, name: str) -> None:
        reply = self.router.switch_model(name)
        self.ui.add_message("JARVIS", reply.text, "jarvis" if reply.ok else "error", lines=reply.lines)
        self._idle()

    def _check_ollama(self) -> None:
        llm = self.router.llm
        name = str(self.cfg["ollama"].get("model", "gemma3:1b"))
        if not llm:
            self.ui.set_health("ollama", "off", "выключена")
            self.ui.set_health("model", "off", name)
            return
        try:
            models = llm.models()
        except LLMError:
            self.ui.set_health("ollama", "err", "не запущена")
            self.ui.set_health("model", "off", name)
            if self._ollama_state != "off":
                self._ollama_state = "off"
                self.ui.add_message("СИСТЕМА", "Ollama недоступна — работают только быстрые команды. "
                                               "Запустите приложение Ollama.", "system")
            return
        self.ui.set_health("ollama", "ok", f"online • моделей: {len(models)}")
        have = name in models or f"{name}:latest" in models
        if have:
            self.ui.set_health("model", "ok", name)
            if not self._warmed:
                self._warmed = True
                threading.Thread(target=llm.warmup, daemon=True).start()
            self._ollama_state = "ok"
        else:
            self.ui.set_health("model", "err", f"{name}: не найдена")
            if self._ollama_state != "nomodel":
                self._ollama_state = "nomodel"
                self.ui.add_message("СИСТЕМА", f"Модель «{name}» не установлена. Выполните: ollama pull {name}",
                                    "system")

    # ── настройки и диагностика ──────────────────────────────────────────────
    def settings_saved(self, changes: dict) -> None:
        restart = False
        for key, value in changes.items():
            d = self.cfg.data
            *path, last = key.split(".")
            for p in path:
                d = d[p]
            if key in ("stt.input_device", "stt.model_path") and d.get(last) != value:
                restart = True
            d[last] = value
        self.cfg.save()
        if self.router.llm:
            self.router.llm._model = None
        self.ui.set_health("model", "off", str(self.cfg["ollama"].get("model")))
        self.ui.set_health("tts", "ok" if self.cfg["tts"].get("enabled", True) else "off",
                           str(self.cfg["tts"].get("mode", "edge")))
        self.ui.add_message("СИСТЕМА", "Настройки сохранены.", "system")
        if restart and self.stt.running:
            threading.Thread(target=self._restart_stt, daemon=True).start()
        self._ollama_state = ""
        self._warmed = False

    def _restart_stt(self) -> None:
        self.stt.stop()
        self.stt.start()

    def run_diag(self, log_fn, on_level, stop_evt, done) -> None:
        def work():
            was_running = self.stt.running
            if was_running:
                self.stt.stop()
            self._set_state("THINKING", "диагностика микрофона")
            ok = False
            try:
                ok = run_diagnostics(self.cfg["stt"], log_fn, on_level=on_level, stop_evt=stop_evt)
            except Exception as e:                            # noqa: BLE001
                log.exception("diag")
                log_fn("err", f"Диагностика прервана: {e}")
            finally:
                done(ok)
                if was_running:
                    self.stt.start()
                self._idle()
        threading.Thread(target=work, name="JarvisDiag", daemon=True).start()

    # ── завершение ───────────────────────────────────────────────────────────
    def close(self) -> None:
        self._stop_bg.set()
        try:
            self.hotkey.stop()
            if self.tray:
                self.tray.stop()
            self.voice.shutdown()
            self.stt.stop()
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.cfg.save()
        except Exception:                                     # noqa: BLE001
            log.debug("close", exc_info=True)


# ─────────────────────────────────────────────────────────────────────────────
#  Автозапуск: команда, которую видит Windows в реестре
# ─────────────────────────────────────────────────────────────────────────────
def _autostart_command() -> str:
    """Команда для ключа автозапуска.

    Если это собранный .exe (PyInstaller) — просто запускаем сам exe со флагом
    --start-hidden, Python на машине для этого не нужен.

    Если это обычный запуск из исходников — запускаем pythonw (без консоли) на
    отдельном .pyw-скрипте, который сам добавляет проект в sys.path. Так автозапуск
    работает независимо от того, какая «рабочая папка» окажется у процесса при
    загрузке Windows (Run-ключи её не гарантируют, поэтому полагаться на
    относительный `-m jarvis` нельзя)."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --start-hidden'
    project_root = Path(__file__).resolve().parent.parent
    wrapper = project_root / "run_jarvis_hidden.pyw"
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    interpreter = pythonw if pythonw.exists() else exe
    return f'"{interpreter}" "{wrapper}"'


# ─────────────────────────────────────────────────────────────────────────────
#  Консольные режимы
# ─────────────────────────────────────────────────────────────────────────────
def check_project() -> int:
    cfg = Config()
    build_router(cfg)
    print("JARVIS: проверка окружения")
    print(f"  Инструментов: {len(tools.REGISTRY)}")
    for pkg in ("vosk", "sounddevice", "pyaudio", "pyttsx3", "win32com", "edge_tts", "pygame", "pycaw",
               "psutil", "pystray", "PIL"):
        try:
            __import__(pkg)
            print(f"  [ok]  {pkg}")
        except Exception as e:                                # noqa: BLE001
            optional = pkg in ("pyaudio", "pystray", "PIL")
            print(f"  [{'--' if optional else 'xx'}]  {pkg}: {type(e).__name__}"
                 + ("  (необязателен)" if optional else ""))
    model = find_model(str(cfg["stt"].get("model_path", "")))
    print(f"  Модель Vosk: {model or 'НЕ НАЙДЕНА (запустите install_voice.bat)'}")
    devs = unique_input_devices(list_input_devices())
    print(f"  Микрофонов: {len(devs)}")
    for d in devs:
        print(f"     [{d['index']}] {d['name']}" + ("  (по умолчанию)" if d["default"] else ""))
    try:
        models = OllamaClient(cfg["ollama"]).models()
        print(f"  Ollama: online, модели: {', '.join(models) or '—'}")
    except LLMError as e:
        print(f"  Ollama: {e}")
    print(f"  Горячая клавиша: {cfg.data.get('hotkey', 'win+j')}")
    print(f"  Автозапуск: {'включён' if winapi.is_autostart() else 'выключен'}")
    print(f"  Конфиг: {cfg.path}")
    return 0


def cli_diag() -> int:
    cfg = Config()
    marks = {"ok": "[ ok ]", "warn": "[warn]", "err": "[FAIL]", "info": "       ", "step": "\n=="}
    ok = run_diagnostics(cfg["stt"], lambda k, m: print(f"{marks.get(k, '')} {m}", flush=True))
    return 0 if ok else 1


VOSK_MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"


def download_model() -> int:
    """То же самое, что download_vosk_model.py, но только на stdlib (urllib, zipfile) —
    работает и из собранного .exe, где отдельного Python на машине может не быть."""
    import urllib.request
    import zipfile

    root = data_dir()
    name = "vosk-model-small-ru-0.22"
    target = root / name
    if target.exists() and (target / "conf").exists():
        print(f"Модель уже установлена: {target}")
        return 0
    root.mkdir(parents=True, exist_ok=True)
    zip_path = root / f"{name}.zip"
    print("Скачиваю русскую модель Vosk (~50 МБ)...")
    try:
        def hook(block, block_size, total):
            if total > 0:
                pct = min(100, block * block_size * 100 // total)
                print(f"\r  {pct}%", end="", flush=True)
        urllib.request.urlretrieve(VOSK_MODEL_URL, zip_path, reporthook=hook)
        print()
    except OSError as e:
        print(f"Скачивание не удалось: {e}")
        print(f"Скачайте вручную и распакуйте сюда: {root}")
        print("Ссылка:", VOSK_MODEL_URL)
        return 1
    print("Распаковываю...")
    try:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(root)
    except zipfile.BadZipFile:
        print(f"Скачанный файл повреждён (обрыв загрузки?). Удалите и попробуйте снова: {zip_path}")
        return 1
    try:
        zip_path.unlink()
    except OSError:
        pass
    if not (target / "conf").exists():
        print(f"Распаковалось, но ожидаемой структуры папок нет. Проверьте: {root}")
        return 1
    print(f"Готово: {target}")
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Jarvis")
    parser.add_argument("--check", action="store_true", help="проверить окружение")
    parser.add_argument("--diag", action="store_true", help="диагностика микрофона и Vosk в консоли")
    parser.add_argument("--download-model", action="store_true",
                        help="скачать русскую модель Vosk (без Python — работает и из .exe)")
    parser.add_argument("--start-hidden", action="store_true",
                        help="запуститься сразу в трей, без видимого окна (для автозапуска)")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.debug)
    if args.check:
        return check_project()
    if args.diag:
        return cli_diag()
    if args.download_model:
        return download_model()

    if sys.platform == "win32":
        import ctypes
        if not winapi.single_instance():
            log.info("JARVIS уже запущен — завершаю эту копию")
            try:
                ctypes.windll.user32.MessageBoxW(
                    0, "JARVIS уже запущен — посмотрите значок в системном трее рядом с часами.",
                    "JARVIS", 0x40)                           # MB_ICONINFORMATION
            except Exception:                                 # noqa: BLE001
                pass
            return 0
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)    # чёткий текст на HiDPI
        except Exception:                                     # noqa: BLE001
            pass

    import tkinter as tk
    root = tk.Tk()
    app = JarvisApp(root, Config(), start_hidden=args.start_hidden)

    def on_tk_error(exc, val, tb):
        log.error("Ошибка интерфейса", exc_info=(exc, val, tb))
        app.ui.show_error(f"Ошибка интерфейса: {val}")
    root.report_callback_exception = on_tk_error

    def on_thread_error(args):
        log.error("Необработанная ошибка в потоке %s", args.thread.name if args.thread else "?",
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        app.ui.show_error(f"Ошибка в потоке {args.thread.name if args.thread else ''}: {args.exc_value}")
    threading.excepthook = on_thread_error

    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
