"""Иконка в системном трее.

Использует pystray (+ Pillow для рисования иконки) — это опциональная зависимость:
если пакетов нет, TrayIcon.start() возвращает False и JARVIS работает как обычное
окно (закрытие крестиком завершает программу, а не прячет её). Так что установка
pystray/Pillow не обязательна, но без них не будет ни трея, ни сворачивания в фон.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

log = logging.getLogger("jarvis.tray")


def _make_image(size: int = 64):
    """Рисует тот же «ядро-орб», что и в главном окне: тёмный фон, циановое кольцо."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = size / 2
    rings = [
        (size * 0.47, (6, 12, 24, 255)),      # тёмная подложка
        (size * 0.47, (22, 40, 63, 255), 2),  # тонкая рамка
        (size * 0.30, (56, 217, 255, 255)),   # циановое кольцо
        (size * 0.22, (6, 12, 24, 255)),      # внутренняя тьма
        (size * 0.12, (56, 217, 255, 255)),   # ядро
    ]
    for spec in rings:
        r, col = spec[0], spec[1]
        box = [cx - r, cy - r, cx + r, cy + r]
        if len(spec) == 3:
            d.ellipse(box, outline=col, width=spec[2])
        else:
            d.ellipse(box, fill=col)
    return img


class TrayIcon:
    """handlers: show, settings, diag, quit — обычные функции без аргументов.
    autostart: (get() -> bool, set(bool) -> None) — состояние автозапуска."""

    def __init__(self, on_show: Callable[[], None], on_settings: Callable[[], None],
                 on_diag: Callable[[], None], on_quit: Callable[[], None],
                 get_autostart: Callable[[], bool], set_autostart: Callable[[bool], None]):
        self.on_show = on_show
        self.on_settings = on_settings
        self.on_diag = on_diag
        self.on_quit = on_quit
        self.get_autostart = get_autostart
        self.set_autostart = set_autostart
        self._icon = None
        self._thread: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> bool:
        try:
            import pystray
            from pystray import Menu, MenuItem
        except ImportError:
            log.info("pystray не установлен — трей недоступен (pip install pystray pillow)")
            return False
        try:
            image = _make_image()
        except ImportError:
            log.info("Pillow не установлен — трей недоступен (pip install pillow)")
            return False

        def checked(_item):
            try:
                return bool(self.get_autostart())
            except Exception:                                 # noqa: BLE001
                return False

        def toggle_autostart(_icon, _item):
            try:
                self.set_autostart(not self.get_autostart())
            except Exception:                                 # noqa: BLE001
                log.exception("autostart toggle")

        menu = Menu(
            MenuItem("Показать JARVIS", lambda _i, _it: self.on_show(), default=True),
            MenuItem("Диагностика", lambda _i, _it: self.on_diag()),
            MenuItem("Настройки", lambda _i, _it: self.on_settings()),
            MenuItem("Запускать с Windows", toggle_autostart, checked=checked),
            Menu.SEPARATOR,
            MenuItem("Выход", lambda icon, _it: self._quit(icon)),
        )
        try:
            self._icon = pystray.Icon("jarvis", image, "JARVIS", menu)
            self._thread = threading.Thread(target=self._run, name="JarvisTray", daemon=True)
            self._thread.start()
        except Exception as e:                                # noqa: BLE001
            log.warning("Не удалось запустить иконку в трее: %s", e)
            self._icon = None
            return False
        return True

    def _run(self) -> None:
        try:
            self._icon.run()
        except Exception:                                     # noqa: BLE001
            log.exception("Иконка в трее упала")

    def _quit(self, icon) -> None:
        try:
            self.on_quit()
        finally:
            try:
                icon.stop()
            except Exception:                                 # noqa: BLE001
                pass

    def notify(self, title: str, message: str) -> None:
        if self._icon:
            try:
                self._icon.notify(message, title)
            except Exception:                                 # noqa: BLE001
                pass

    def refresh(self) -> None:
        if self._icon:
            try:
                self._icon.update_menu()
            except Exception:                                 # noqa: BLE001
                pass

    def stop(self) -> None:
        if self._icon:
            try:
                self._icon.stop()
            except Exception:                                 # noqa: BLE001
                pass
        self._icon = None
