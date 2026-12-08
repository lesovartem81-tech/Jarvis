"""Глобальная горячая клавиша (по умолчанию Win+J) — работает из любого окна Windows,
не только когда JARVIS в фокусе.

Реализовано через ctypes RegisterHotKey с hWnd=None: горячая клавиша регистрируется на
ПОТОК, а не на окно — это официально поддерживаемый Windows способ, не требующий создания
скрытого окна или сторонних библиотек (pywin32, keyboard и т. п.). Поток крутит обычный
GetMessage-цикл и дожидается WM_HOTKEY; для остановки ему посылается WM_QUIT.
"""
from __future__ import annotations

import ctypes
import logging
import re
import sys
import threading
from ctypes import wintypes
from typing import Callable, Optional

log = logging.getLogger("jarvis.hotkey")

IS_WIN = sys.platform == "win32"

MOD = {"ctrl": 0x0002, "control": 0x0002, "alt": 0x0001, "shift": 0x0004, "win": 0x0008, "windows": 0x0008}
MOD_NOREPEAT = 0x4000          # не повторять, пока клавиша удерживается (Windows 7+)
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

VK = {"enter": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
      "delete": 0x2E, "home": 0x24, "end": 0x23, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28}
VK.update({f"f{i}": 0x6F + i for i in range(1, 13)})


def parse_spec(spec: str) -> Optional[tuple[int, int]]:
    """'win+j' → (MOD_WIN, VK_J). Возвращает None, если сочетание не разобрать."""
    parts = [p.strip().lower() for p in re.split(r"[+\s]+", spec or "") if p.strip()]
    if not parts:
        return None
    mods = 0
    key: Optional[str] = None
    for p in parts:
        if p in MOD:
            mods |= MOD[p]
        elif key is None:
            key = p
        else:
            return None                                       # два «обычных» ключа — не наше сочетание
    if key is None:
        return None
    if key in VK:
        vk = VK[key]
    elif len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    else:
        return None
    return mods, vk


class GlobalHotkey:
    """Одна горячая клавиша за раз. start(spec, callback) → True, если Windows её зарегистрировала."""

    def __init__(self):
        self._thread: Optional[threading.Thread] = None
        self._thread_id = 0
        self._id = 1
        self._stop_flag = False

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, spec: str, callback: Callable[[], None]) -> bool:
        """callback вызывается в СВОЁМ (не Tk) потоке — вызывающая сторона сама должна
        передать управление в главный поток (например, через UI.post)."""
        if not IS_WIN:
            return False
        parsed = parse_spec(spec)
        if not parsed:
            log.warning("Не удалось разобрать горячую клавишу: %r", spec)
            return False
        self.stop()
        ready = threading.Event()
        result = {"ok": False}

        def run():
            user32 = ctypes.windll.user32
            self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
            mods, vk = parsed
            result["ok"] = bool(user32.RegisterHotKey(None, self._id, mods | MOD_NOREPEAT, vk))
            ready.set()
            if not result["ok"]:
                return
            msg = wintypes.MSG()
            try:
                while not self._stop_flag:
                    r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if r <= 0:                                # WM_QUIT (0) или ошибка (-1)
                        break
                    if msg.message == WM_HOTKEY and msg.wParam == self._id:
                        try:
                            callback()
                        except Exception:                     # noqa: BLE001
                            log.exception("Ошибка обработчика горячей клавиши")
            finally:
                user32.UnregisterHotKey(None, self._id)

        self._stop_flag = False
        self._thread = threading.Thread(target=run, name="JarvisHotkey", daemon=True)
        self._thread.start()
        if not ready.wait(2.0):
            log.warning("Поток горячей клавиши не ответил вовремя")
            return False
        if not result["ok"]:
            log.warning("Windows отказалась регистрировать %r — сочетание уже занято другой программой", spec)
            self._thread = None
        return result["ok"]

    def stop(self) -> None:
        if not self.running:
            self._thread = None
            return
        self._stop_flag = True
        try:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        except Exception:                                     # noqa: BLE001
            pass
        self._thread.join(timeout=1.5)
        self._thread = None
