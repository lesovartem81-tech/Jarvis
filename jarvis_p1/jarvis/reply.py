"""Единый формат ответа ассистента."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Reply:
    text: str
    ok: bool = True
    lines: list = field(default_factory=list)   # дополнительные строки (результаты поиска и т.п.)
    confirm: bool = False                       # ждём «да/нет»
    silent: bool = False                        # не озвучивать
    hide: bool = False                          # сразу спрятать панель
    unresolved: bool = False                    # не нашли цель — можно передать ИИ
