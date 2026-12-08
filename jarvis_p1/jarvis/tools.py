"""Реестр «инструментов» — всех действий, которые умеет выполнять Джарвис.

Каждое действие — обычная функция с декоратором @tool. Тот же реестр использует
быстрый разбор команд (router.py) и ИИ-модель: список инструментов автоматически
попадает в её системный промпт.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from . import winapi
from .config import data_dir
from .nlp import normalize, score, translit
from .reply import Reply

log = logging.getLogger("jarvis.tools")


# ─────────────────────────────────────────────────────────────────────────────
#  Связь с интерфейсом и общее состояние
# ─────────────────────────────────────────────────────────────────────────────
class Hooks:
    """Интерфейс подставляет свои реализации при запуске."""
    notify: Callable[[str], None] = staticmethod(lambda text: None)     # показать/озвучить уведомление
    prep_input: Callable[[], None] = staticmethod(lambda: None)         # спрятать панель, вернуть фокус
    target: Callable[[], int] = staticmethod(lambda: 0)                 # окно, бывшее активным до панели


hooks = Hooks()


class State:
    apps = None                       # AppIndex
    user_aliases: dict = {}           # из config.json
    last_results: list = []           # результаты последнего поиска файлов
    timers: list = []                 # (Timer, время срабатывания, подпись)


STATE = State()


# ─────────────────────────────────────────────────────────────────────────────
#  Таблицы: приложения, сайты, папки, страницы настроек
# ─────────────────────────────────────────────────────────────────────────────
APP_ALIASES = {
    "хром": "Google Chrome", "хроме": "Google Chrome", "гугл хром": "Google Chrome",
    "chrome": "Google Chrome", "браузер": "@browser", "эдж": "Microsoft Edge", "едж": "Microsoft Edge",
    "фаерфокс": "Firefox", "файрфокс": "Firefox", "лиса": "Firefox", "опера": "Opera",
    "телеграм": "Telegram", "телега": "Telegram", "телеграмм": "Telegram", "дискорд": "Discord",
    "стим": "Steam", "спотифай": "Spotify", "ватсап": "WhatsApp", "вотсап": "WhatsApp",
    "ворд": "Word", "эксель": "Excel", "excel": "Excel", "повер поинт": "PowerPoint",
    "павер поинт": "PowerPoint", "пауэрпоинт": "PowerPoint", "аутлук": "Outlook",
    "блокнот": "@notepad", "калькулятор": "@calc", "проводник": "@explorer", "explorer": "@explorer",
    "диспетчер задач": "@taskmgr", "диспетчер": "@taskmgr", "терминал": "@terminal",
    "командная строка": "@cmd", "консоль": "@cmd", "панель управления": "@control",
    "паинт": "@paint", "пейнт": "@paint", "настройки": "@settings", "параметры": "@settings",
    "ножницы": "Snipping Tool", "код": "Visual Studio Code", "вс код": "Visual Studio Code",
    "vs code": "Visual Studio Code", "визуал студио": "Visual Studio", "обс": "OBS Studio",
    "зум": "Zoom", "тимс": "Teams", "олама": "Ollama", "оллама": "Ollama", "майнкрафт": "Minecraft",
    "фотошоп": "Photoshop", "блендер": "Blender", "юнити": "Unity Hub", "стим": "Steam",
    "реестр": "@regedit", "редактор реестра": "@regedit", "regedit": "@regedit",
    "службы": "@services", "диспетчер устройств": "@devmgmt", "управление дисками": "@diskmgmt",
    "просмотр событий": "@eventvwr", "журнал событий": "@eventvwr", "монитор ресурсов": "@resmon",
    "конфигурация системы": "@msconfig", "конфигурацию системы": "@msconfig",
    "очистка диска": "@cleanmgr", "очистку диска": "@cleanmgr",
    "диагностика directx": "@dxdiag", "dxdiag": "@dxdiag", "монитор производительности": "@perfmon",
    "редактор групповых политик": "@gpedit", "таблица символов": "@charmap",
    "таблицу символов": "@charmap",
    "экранная клавиатура": "@osk", "экранную клавиатуру": "@osk", "лупа": "@magnify",
    "лупу": "@magnify", "экранная лупа": "@magnify", "экранную лупу": "@magnify",
    "микшер громкости": "@sndvol",
    "удаленный рабочий стол": "@mstsc", "программы и компоненты": "@programs",
    "установка и удаление программ": "@programs", "сетевые подключения": "@network_conn",
    "электропитание": "@power_opts", "дата и время": "@date_time",
    "свойства мыши": "@mouse_cpl", "свойства системы": "@sysprop", "брандмауэр": "@firewall",
    "файрвол": "@firewall", "поверщелл": "@powershell", "повершелл": "@powershell",
    "powershell": "@powershell", "поверщелл от администратора": "@powershell_admin",
    "повершелл от администратора": "@powershell_admin", "powershell от администратора": "@powershell_admin",
    "командная строка от администратора": "@cmd_admin", "командную строку от администратора": "@cmd_admin",
    "cmd от администратора": "@cmd_admin", "консоль от администратора": "@cmd_admin",
}

SPECIAL_EXE = {"@notepad": "notepad.exe", "@calc": "calc.exe", "@explorer": "explorer.exe",
               "@taskmgr": "taskmgr.exe", "@cmd": "cmd.exe", "@control": "control.exe",
               "@paint": "mspaint.exe", "@terminal": "wt.exe", "@regedit": "regedit.exe",
               "@services": "services.msc", "@devmgmt": "devmgmt.msc", "@diskmgmt": "diskmgmt.msc",
               "@eventvwr": "eventvwr.msc", "@resmon": "resmon.exe", "@msconfig": "msconfig.exe",
               "@cleanmgr": "cleanmgr.exe", "@dxdiag": "dxdiag.exe", "@perfmon": "perfmon.exe",
               "@gpedit": "gpedit.msc", "@charmap": "charmap.exe", "@osk": "osk.exe",
               "@magnify": "magnify.exe", "@sndvol": "sndvol.exe", "@mstsc": "mstsc.exe",
               "@programs": "appwiz.cpl", "@network_conn": "ncpa.cpl", "@power_opts": "powercfg.cpl",
               "@date_time": "timedate.cpl", "@display_cpl": "desk.cpl", "@mouse_cpl": "main.cpl",
               "@sysprop": "sysdm.cpl", "@firewall": "firewall.cpl", "@powershell": "powershell.exe",
               "@powershell_admin": "@admin:powershell.exe", "@cmd_admin": "@admin:cmd.exe"}

SITES = {
    "ютуб": "https://youtube.com", "youtube": "https://youtube.com", "гугл": "https://google.com",
    "google": "https://google.com", "почта": "https://mail.google.com", "гмейл": "https://mail.google.com",
    "вк": "https://vk.com", "вконтакте": "https://vk.com", "гитхаб": "https://github.com",
    "github": "https://github.com", "реддит": "https://reddit.com", "твиттер": "https://x.com",
    "википедия": "https://ru.wikipedia.org", "карты": "https://maps.google.com",
    "переводчик": "https://translate.google.com", "яндекс": "https://ya.ru",
    "авито": "https://avito.ru", "озон": "https://ozon.ru", "кинопоиск": "https://kinopoisk.ru",
    "твич": "https://twitch.tv", "чатгпт": "https://chatgpt.com", "чат гпт": "https://chatgpt.com",
    "клод": "https://claude.ai", "claude": "https://claude.ai", "нетфликс": "https://netflix.com",
}

FOLDERS = {
    "загрузки": "shell:Downloads", "загрузка": "shell:Downloads", "документы": "shell:Personal",
    "рабочий стол": "shell:Desktop", "изображения": "shell:My Pictures", "картинки": "shell:My Pictures",
    "фото": "shell:My Pictures", "музыка": "shell:My Music", "видео": "shell:My Video",
    "корзина": "shell:RecycleBinFolder", "корзину": "shell:RecycleBinFolder",
    "этот компьютер": "shell:MyComputerFolder", "мой компьютер": "shell:MyComputerFolder",
}

SETTINGS = [
    (("bluetooth", "блютуз", "блютус"), "ms-settings:bluetooth"),
    (("wi-fi", "wifi", "вайфай", "вай фай", "интернет", "сеть", "сети"), "ms-settings:network"),
    (("звук", "звука", "аудио"), "ms-settings:sound"),
    (("экран", "дисплей", "яркост", "разрешени"), "ms-settings:display"),
    (("ночной свет", "ночного света"), "ms-settings:nightlight"),
    (("обновлен", "update"), "ms-settings:windowsupdate"),
    (("автозагрузк",), "ms-settings:startupapps"),
    (("по умолчанию",), "ms-settings:defaultapps"),
    (("приложен",), "ms-settings:appsfeatures"),
    (("фон", "обои", "персонализац", "тем"), "ms-settings:personalization"),
    (("питани", "сон", "батаре"), "ms-settings:powersleep"),
    (("аккаунт", "учетн", "учётн"), "ms-settings:yourinfo"),
    (("язык", "регион", "раскладк"), "ms-settings:regionlanguage"),
    (("клавиатур",), "ms-settings:typing"),
    (("мыш", "тачпад"), "ms-settings:mousetouchpad"),
    (("уведомлен",), "ms-settings:notifications"),
    (("хранилищ", "память диск", "диск"), "ms-settings:storagesense"),
    (("принтер",), "ms-settings:printers"),
    (("конфиденциальн", "приватност"), "ms-settings:privacy"),
    (("голос", "речь", "микрофон"), "ms-settings:speech"),
]

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
          "октября", "ноября", "декабря"]


# ─────────────────────────────────────────────────────────────────────────────
#  Реестр
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class Tool:
    name: str
    desc: str
    params: dict
    func: Callable
    danger: bool = False
    confirm_text: str = ""


REGISTRY: dict[str, Tool] = {}


def tool(name: str, desc: str, params: Optional[dict] = None, danger: bool = False, confirm: str = ""):
    def deco(fn):
        REGISTRY[name] = Tool(name, desc, params or {}, fn, danger, confirm)
        return fn
    return deco


def describe_tools() -> str:
    lines = []
    for t in REGISTRY.values():
        args = ", ".join(f"{k}: {v}" for k, v in t.params.items())
        lines.append(f"- {t.name}({args}) — {t.desc}")
    return "\n".join(lines)


def call(tool_name: str, **args) -> Reply:
    """Вызывает инструмент по имени. Параметр называется tool_name (а не name!) специально:

    у некоторых инструментов (close_app, switch_window…) СВОЙ параметр называется "name",
    и он приходит внутри **args. Если бы первый параметр этой функции тоже назывался "name",
    вызов call("close_app", name="chrome") падал бы с TypeError: got multiple values for
    argument 'name' — именно так и было раньше.
    """
    t = REGISTRY.get(tool_name)
    if not t:
        return Reply(f"Не знаю действия «{tool_name}».", ok=False)
    try:
        kwargs = {k: v for k, v in args.items() if k in t.params}
        r = t.func(**kwargs)
    except winapi.NotWindows as e:
        return Reply(str(e), ok=False)
    except ImportError as e:
        return Reply(f"Не хватает пакета {e.name}. Выполните: pip install -r requirements.txt", ok=False)
    except Exception as e:                           # noqa: BLE001
        log.exception("Ошибка инструмента %s", tool_name)
        return Reply(f"Не получилось: {e}", ok=False)
    return r if isinstance(r, Reply) else Reply(str(r))


# ─────────────────────────────────────────────────────────────────────────────
#  Вспомогательное
# ─────────────────────────────────────────────────────────────────────────────
def plural(n: int, forms: tuple[str, str, str]) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return f"{n} {forms[0]}"
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return f"{n} {forms[1]}"
    return f"{n} {forms[2]}"


def fmt_duration(sec: int) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    parts = []
    if h:
        parts.append(plural(h, ("час", "часа", "часов")))
    if m:
        parts.append(plural(m, ("минуту", "минуты", "минут")))
    if s and not h:
        parts.append(plural(s, ("секунду", "секунды", "секунд")))
    return " ".join(parts) or "0 секунд"


def _target_hwnd() -> int:
    """Окно, к которому относится команда: то, что было активным до появления панели."""
    h = hooks.target()
    if not h or not winapi.is_window(h):
        h = winapi.foreground()
    if not h or winapi.window_class(h) in winapi.PROTECTED_CLASSES:
        return 0
    return h


def _looks_like_url(q: str) -> bool:
    return bool(re.match(r"^(https?://|www\.)\S+$", q, re.I) or
                re.match(r"^[\w-]+(\.[\w-]+)*\.(com|ru|org|net|io|dev|ai|app|tv|me|co|su|by|ua|kz)(/\S*)?$", q, re.I))


def _open_url(url: str, label: str = "") -> Reply:
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    webbrowser.open(url)
    return Reply(f"Открываю {label or url}.")


def _match_windows(query: str) -> list[tuple[float, int, str]]:
    """Окна, подходящие под запрос (по заголовку и имени процесса)."""
    qn = normalize(query)
    alias = APP_ALIASES.get(qn)
    cands = {qn, translit(qn)}
    if alias and not alias.startswith("@"):
        cands.add(alias.lower())
    if alias and alias.startswith("@"):
        cands.add(SPECIAL_EXE[alias].replace(".exe", ""))
    out = []
    for hwnd, title in winapi.list_windows():
        tl = title.lower()
        exe = winapi.window_exe(hwnd).lower().removesuffix(".exe")
        s = 0.0
        for c in cands:
            if len(c) < 2:
                continue
            if c in tl or c in exe:
                s = max(s, 0.9)
            else:
                s = max(s, score(c, exe) * 0.85)
        if s >= 0.6:
            out.append((s, hwnd, title))
    out.sort(reverse=True)
    return out


# ─────────────────────────────────────────────────────────────────────────────
#  Приложения, сайты, папки, настройки
# ─────────────────────────────────────────────────────────────────────────────
def _launch_special(tag: str) -> Reply:
    exe = SPECIAL_EXE.get(tag)
    if exe and exe.startswith("@admin:"):
        real = exe.split(":", 1)[1]
        if winapi.run_as_admin(real):
            return Reply("Запускаю от администратора — подтвердите запрос Windows.")
        return Reply("Запуск от администратора отменён или не удался.", ok=False)
    if tag == "@settings":
        winapi.open_path("ms-settings:")
        return Reply("Открываю настройки.")
    if tag == "@browser":
        return _open_url("https://www.google.com", "браузер")
    try:
        winapi.open_path(exe)
    except OSError:
        if tag == "@terminal":
            winapi.open_path("cmd.exe")
        else:
            raise
    return Reply("Открываю.")


@tool("open_target", "Открыть программу, сайт, папку или страницу настроек по названию",
      {"query": "что открыть, например «Chrome», «youtube.com», «загрузки»"})
def open_target(query: str) -> Reply:
    q = (query or "").strip().strip(".").strip()
    if not q:
        return Reply("Что открыть?", ok=False)
    q = STATE.user_aliases.get(normalize(q), q)          # свои сокращения из config.json
    if _looks_like_url(q):
        return _open_url(q)
    if os.path.isabs(q) and os.path.exists(q):
        winapi.open_path(q)
        return Reply("Открываю.")
    qn = re.sub(r"^(программу|приложение|игру|папку|сайт|страницу|вкладку)\s+", "", normalize(q))
    if re.match(r"^(настройк\w*|параметр\w*)\b", qn) and qn not in APP_ALIASES:
        return open_settings(qn)
    if qn in FOLDERS:
        winapi.open_path(FOLDERS[qn])
        return Reply(f"Открываю «{qn}».")
    alias = APP_ALIASES.get(qn)
    if alias and alias.startswith("@"):
        return _launch_special(alias)

    cands = [c for c in (alias, qn) if c]
    name, s = STATE.apps.find_many(cands) if STATE.apps and STATE.apps.apps else (None, 0.0)
    if name and s >= 0.72:
        STATE.apps.launch(name)
        return Reply(f"Запускаю {name}.")
    if qn in SITES:
        return _open_url(SITES[qn], qn)
    if name and s >= 0.55:
        STATE.apps.launch(name)
        return Reply(f"Запускаю {name}.")
    return Reply(f"Не нашёл «{q}».", ok=False, unresolved=True)


@tool("open_settings", "Открыть раздел настроек Windows (звук, экран, bluetooth, wi-fi, обновления…)",
      {"page": "название раздела"})
def open_settings(page: str = "") -> Reply:
    p = normalize(page)
    for keys, uri in SETTINGS:
        if any(k in p for k in keys):
            winapi.open_path(uri)
            return Reply("Открываю настройки.")
    winapi.open_path("ms-settings:")
    return Reply("Открываю настройки.")


@tool("close_app", "Закрыть программу по названию (мягко, как крестиком)",
      {"name": "название программы или окна"})
def close_app(name: str) -> Reply:
    found = [(s, h, t) for s, h, t in _match_windows(name) if s >= 0.75]
    if not found:
        return Reply(f"Не вижу открытого «{name}».", ok=False, unresolved=True)
    for _, h, _t in found:
        winapi.close_window(h)
    return Reply(f"Закрываю {name}.")


@tool("force_close_app", "Принудительно завершить зависшую программу (когда обычное закрытие не помогает)",
      {"name": "название программы или окна"}, danger=True,
      confirm="Принудительно завершить программу? Несохранённые данные в ней пропадут.")
def force_close_app(name: str) -> Reply:
    found = [(s, h, t) for s, h, t in _match_windows(name) if s >= 0.7]
    if not found:
        return Reply(f"Не вижу открытого «{name}».", ok=False, unresolved=True)
    killed = set()
    errors = []
    for _, h, _t in found:
        exe = winapi.window_exe(h)
        pid = winapi.window_pid(h)
        if pid in killed:
            continue
        try:
            winapi.run_hidden(["taskkill", "/PID", str(pid), "/F", "/T"], timeout=5)
            killed.add(pid)
        except Exception as e:                           # noqa: BLE001
            errors.append(f"{exe or pid}: {e}")
    if not killed:
        return Reply(f"Не получилось завершить «{name}»: {'; '.join(errors) or 'неизвестная ошибка'}.",
                     ok=False)
    return Reply(f"Завершил принудительно: {name}.")


@tool("switch_window", "Переключиться на уже открытое окно или программу",
      {"title": "часть заголовка окна или название программы"})
def switch_window(title: str) -> Reply:
    found = _match_windows(title)
    if not found:
        return Reply(f"Окно «{title}» не найдено.", ok=False, unresolved=True)
    _, hwnd, t = found[0]
    winapi.activate(hwnd)
    return Reply(f"Переключаюсь: {t[:48]}.", hide=True)


@tool("list_windows", "Показать список открытых окон")
def list_windows() -> Reply:
    wins = winapi.list_windows()
    if not wins:
        return Reply("Открытых окон не вижу.")
    return Reply(f"Открыто окон: {len(wins)}.", lines=[t[:60] for _, t in wins[:8]], silent=False)


# ─────────────────────────────────────────────────────────────────────────────
#  Управление окнами
# ─────────────────────────────────────────────────────────────────────────────
@tool("window_action", "Действие с текущим окном: свернуть, развернуть, восстановить или закрыть",
      {"action": "minimize | maximize | restore | close"})
def window_action(action: str) -> Reply:
    h = _target_hwnd()
    if not h:
        return Reply("Нет активного окна.", ok=False)
    if action == "minimize":
        winapi.show_window(h, winapi.SW_MINIMIZE)
        return Reply("Свернул.", hide=True, silent=True)
    if action == "maximize":
        winapi.show_window(h, winapi.SW_MAXIMIZE)
        return Reply("Развернул.", hide=True, silent=True)
    if action == "restore":
        winapi.show_window(h, winapi.SW_RESTORE)
        return Reply("Восстановил.", hide=True, silent=True)
    if action == "close":
        winapi.close_window(h)
        return Reply("Закрываю.", hide=True, silent=True)
    return Reply("Не знаю такого действия с окном.", ok=False)


@tool("snap_window", "Прижать текущее окно к части экрана",
      {"where": "left | right | top | bottom | topleft | topright | bottomleft | bottomright"})
def snap_window(where: str) -> Reply:
    where = (where or "").lower().replace("_", "").replace("-", "")
    if where not in ("left", "right", "top", "bottom", "topleft", "topright", "bottomleft", "bottomright"):
        return Reply("Куда прижать окно?", ok=False)
    h = _target_hwnd()
    if not h:
        return Reply("Нет активного окна.", ok=False)
    winapi.snap(h, where)
    return Reply("Готово.", hide=True, silent=True)


@tool("move_to_next_monitor", "Перенести текущее окно на другой монитор")
def move_to_next_monitor() -> Reply:
    h = _target_hwnd()
    if not h:
        return Reply("Нет активного окна.", ok=False)
    hooks.prep_input()
    winapi.activate(h)
    time.sleep(0.15)
    winapi.press_keys("win+shift+right")
    return Reply("Перенёс.", hide=True, silent=True)


@tool("show_desktop", "Свернуть все окна / показать рабочий стол")
def show_desktop() -> Reply:
    hooks.prep_input()
    winapi.press_keys("win+d")
    return Reply("Рабочий стол.", hide=True, silent=True)


# ─────────────────────────────────────────────────────────────────────────────
#  Звук, яркость, тема, питание
# ─────────────────────────────────────────────────────────────────────────────
def _int(v, default=0) -> int:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return default


@tool("set_volume", "Установить громкость", {"percent": "число 0–100"})
def set_volume(percent) -> Reply:
    p = max(0, min(100, _int(percent)))
    winapi.set_volume(p)
    return Reply(f"Громкость {p}.", silent=False)


@tool("change_volume", "Изменить громкость на N процентов (плюс — громче, минус — тише)",
      {"delta": "целое число, например 10 или -10"})
def change_volume(delta) -> Reply:
    cur = winapi.get_volume()
    p = max(0, min(100, cur + _int(delta)))
    winapi.set_volume(p)
    return Reply(f"Громкость {p}.")


@tool("mute", "Выключить или включить звук", {"state": "on (без звука) | off (со звуком) | toggle"})
def mute(state: str = "toggle") -> Reply:
    s = (state or "toggle").lower()
    new = (not winapi.get_mute()) if s == "toggle" else s in ("on", "true", "1", "да")
    winapi.set_mute(new)
    return Reply("Звук выключен." if new else "Звук включён.")


@tool("set_brightness", "Установить яркость экрана", {"percent": "число 0–100"})
def set_brightness(percent) -> Reply:
    p = max(0, min(100, _int(percent)))
    try:
        winapi.set_brightness(p)
    except Exception as e:                           # noqa: BLE001
        log.warning("brightness: %s", e)
        return Reply("Яркость этого монитора программно не меняется.", ok=False)
    return Reply(f"Яркость {p}.")


@tool("change_brightness", "Изменить яркость на N процентов", {"delta": "целое число, например 10 или -10"})
def change_brightness(delta) -> Reply:
    try:
        cur = winapi.get_brightness()
    except Exception:                                # noqa: BLE001
        return Reply("Яркость этого монитора программно не меняется.", ok=False)
    return set_brightness(cur + _int(delta))


@tool("set_theme", "Переключить тему Windows", {"mode": "dark | light"})
def set_theme(mode: str) -> Reply:
    dark = str(mode).lower() in ("dark", "темная", "тёмная", "темный")
    winapi.set_dark_mode(dark)
    return Reply("Тёмная тема." if dark else "Светлая тема.")


@tool("lock_screen", "Заблокировать компьютер")
def lock_screen() -> Reply:
    winapi.lock_screen()
    return Reply("Блокирую.", hide=True, silent=True)


@tool("sleep_pc", "Перевести компьютер в спящий режим")
def sleep_pc() -> Reply:
    winapi.sleep_pc()
    return Reply("Спокойной ночи.", hide=True)


@tool("shutdown_pc", "Выключить компьютер", danger=True, confirm="Выключить компьютер?")
def shutdown_pc() -> Reply:
    winapi.run_hidden(["shutdown", "/s", "/t", "10"])
    return Reply("Выключаю через десять секунд. Скажите «отмени выключение», чтобы остановить.")


@tool("restart_pc", "Перезагрузить компьютер", danger=True, confirm="Перезагрузить компьютер?")
def restart_pc() -> Reply:
    winapi.run_hidden(["shutdown", "/r", "/t", "10"])
    return Reply("Перезагружаю через десять секунд. Скажите «отмени перезагрузку», чтобы остановить.")


@tool("cancel_shutdown", "Отменить запланированное выключение или перезагрузку")
def cancel_shutdown() -> Reply:
    winapi.run_hidden(["shutdown", "/a"])
    return Reply("Отменил.")


@tool("empty_recycle_bin", "Очистить корзину", danger=True, confirm="Очистить корзину без возможности восстановить файлы?")
def empty_recycle_bin() -> Reply:
    out = winapi.powershell("Clear-RecycleBin -Force -ErrorAction Stop; Write-Output OK")
    if "OK" not in out:
        if "0x800" in out or not out:
            return Reply("Корзина уже пуста.")
        return Reply(f"Не получилось очистить корзину: {out[:120]}", ok=False)
    return Reply("Корзина очищена.")


# ─────────────────────────────────────────────────────────────────────────────
#  Клавиатура, ввод, буфер, медиа, скриншоты
# ─────────────────────────────────────────────────────────────────────────────
@tool("type_text", "Напечатать текст в активное окно (диктовка)", {"text": "что напечатать"})
def type_text(text: str) -> Reply:
    if not text:
        return Reply("Что напечатать?", ok=False)
    hooks.prep_input()
    time.sleep(0.2)
    winapi.type_text(text)
    return Reply("Готово.", hide=True, silent=True)


@tool("press_keys", "Нажать сочетание клавиш", {"keys": "например ctrl+c, alt+tab, win+d, f5, enter"})
def press_keys(keys: str) -> Reply:
    hooks.prep_input()
    time.sleep(0.15)
    try:
        winapi.press_keys(keys)
    except ValueError as e:
        return Reply(str(e), ok=False)
    return Reply("Готово.", hide=True, silent=True)


@tool("clipboard_get", "Прочитать, что лежит в буфере обмена")
def clipboard_get() -> Reply:
    t = winapi.get_clipboard().strip()
    if not t:
        return Reply("Буфер пуст.")
    return Reply("В буфере: " + (t[:160] + ("…" if len(t) > 160 else "")), lines=[])


@tool("clipboard_set", "Положить текст в буфер обмена", {"text": "текст"})
def clipboard_set(text: str) -> Reply:
    winapi.set_clipboard(text)
    return Reply("Скопировал.")


@tool("media", "Управление медиа: пауза/пуск, следующий, предыдущий трек, стоп",
      {"action": "playpause | next | prev | stop"})
def media(action: str) -> Reply:
    if action not in ("playpause", "next", "prev", "stop"):
        return Reply("Не понял, что сделать с плеером.", ok=False)
    winapi.press_keys(action)
    return Reply("Готово.", silent=True)


@tool("screenshot", "Сделать скриншот", {"mode": "region (выделить область) | full (весь экран, в Изображения)"})
def screenshot(mode: str = "region") -> Reply:
    hooks.prep_input()
    time.sleep(0.3)
    if mode == "full":
        winapi.press_keys("win+prtsc")
        return Reply("Скриншот сохранён в «Изображения».", hide=True)
    winapi.press_keys("win+shift+s")
    return Reply("Выделите область.", hide=True, silent=True)


# ─────────────────────────────────────────────────────────────────────────────
#  Поиск, время, таймеры
# ─────────────────────────────────────────────────────────────────────────────
@tool("web_search", "Найти в интернете (Google)", {"query": "поисковый запрос"})
def web_search(query: str) -> Reply:
    webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote_plus(query))
    return Reply(f"Ищу: {query}.")


@tool("youtube_search", "Найти видео на YouTube", {"query": "поисковый запрос"})
def youtube_search(query: str) -> Reply:
    webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query))
    return Reply(f"Ищу на YouTube: {query}.")


_SKIP_DIRS = {"node_modules", "__pycache__", "venv", ".venv", "appdata", "$recycle.bin", "site-packages"}


def _search_roots() -> list[str]:
    home = os.path.expanduser("~")
    bases = [home]
    one = os.environ.get("OneDrive")
    if one and os.path.isdir(one):
        bases.append(one)
    roots = []
    for b in bases:
        for sub in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music",
                    "Рабочий стол", "Документы", "Загрузки", "Изображения", "Видео", "Музыка"):
            p = os.path.join(b, sub)
            if os.path.isdir(p) and p not in roots:
                roots.append(p)
    return roots


@tool("find_files", "Найти файл или папку по имени в пользовательских папках", {"query": "часть имени файла"})
def find_files(query: str) -> Reply:
    words = [w for w in normalize(query).split() if len(w) > 1]
    if not words:
        return Reply("Что искать?", ok=False)
    variants = [(w, translit(w)) for w in words]
    deadline = time.time() + 4.0
    hits: list[tuple[float, str]] = []
    for root in _search_roots():
        stack = [root]
        while stack and time.time() < deadline:
            d = stack.pop()
            try:
                it = list(os.scandir(d))
            except OSError:
                continue
            for e in it:
                low = e.name.lower()
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir and (low.startswith(".") or low in _SKIP_DIRS):
                    continue
                if all(any(v in low for v in vs) for vs in variants):
                    try:
                        hits.append((e.stat().st_mtime, e.path))
                    except OSError:
                        pass
                if is_dir:
                    stack.append(e.path)
    hits.sort(reverse=True)
    paths = [p for _, p in hits[:6]]
    STATE.last_results = paths
    if not paths:
        return Reply(f"Ничего не нашёл по запросу «{query}».", ok=False)
    lines = [f"{i}. {os.path.basename(p)}  —  {os.path.dirname(p)}" for i, p in enumerate(paths, 1)]
    return Reply(f"Нашёл {len(paths)}. Скажите «открой первый».", lines=lines)


@tool("open_result", "Открыть файл из последнего поиска по номеру", {"n": "номер, начиная с 1"})
def open_result(n) -> Reply:
    i = _int(n, 1)
    if not STATE.last_results or not 1 <= i <= len(STATE.last_results):
        return Reply("Нет такого результата.", ok=False)
    winapi.open_path(STATE.last_results[i - 1])
    return Reply("Открываю.", hide=True, silent=True)


@tool("get_time", "Сказать текущее время или дату", {"kind": "time | date"})
def get_time(kind: str = "time") -> Reply:
    now = datetime.now()
    if kind == "date":
        return Reply(f"Сегодня {WEEKDAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]} {now.year}.")
    return Reply(f"Сейчас {now:%H:%M}.")


@tool("set_timer", "Поставить таймер или напоминание", {"seconds": "через сколько секунд", "label": "подпись (необязательно)"})
def set_timer(seconds, label: str = "") -> Reply:
    sec = _int(seconds)
    if sec <= 0:
        return Reply("На сколько поставить таймер?", ok=False)
    label = (label or "").strip() or "Время вышло"

    def fire():
        STATE.timers = [t for t in STATE.timers if t[0] is not timer]
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:                            # noqa: BLE001
            pass
        hooks.notify(label if label != "Время вышло" else "Время вышло.")

    timer = threading.Timer(sec, fire)
    timer.daemon = True
    timer.start()
    STATE.timers.append((timer, time.time() + sec, label))
    return Reply(f"Таймер на {fmt_duration(sec)}.")


@tool("list_timers", "Показать активные таймеры")
def list_timers() -> Reply:
    if not STATE.timers:
        return Reply("Активных таймеров нет.")
    lines = [f"{fmt_duration(max(1, int(t - time.time())))} — {lab}" for _, t, lab in STATE.timers]
    return Reply(f"Активных таймеров: {len(lines)}.", lines=lines)


@tool("cancel_timers", "Отменить все таймеры")
def cancel_timers() -> Reply:
    for t, _, _ in STATE.timers:
        t.cancel()
    n = len(STATE.timers)
    STATE.timers = []
    return Reply("Таймеры отменены." if n else "Таймеров и не было.")


# ─────────────────────────────────────────────────────────────────────────────
#  Система: процессор, память, диск, процессы
# ─────────────────────────────────────────────────────────────────────────────
def _gb(n_bytes: float) -> str:
    return f"{n_bytes / (1024 ** 3):.1f}"


@tool("cpu_usage", "Текущая загрузка процессора")
def cpu_usage() -> Reply:
    import psutil
    pct = psutil.cpu_percent(interval=0.3)
    cores = psutil.cpu_count(logical=True) or 0
    return Reply(f"Процессор загружен на {pct:.0f}% ({plural(cores, ('поток', 'потока', 'потоков'))}).")


@tool("memory_usage", "Сколько оперативной памяти используется / свободно")
def memory_usage() -> Reply:
    import psutil
    vm = psutil.virtual_memory()
    return Reply(f"Память занята на {vm.percent:.0f}% — {_gb(vm.used)} из {_gb(vm.total)} ГБ. "
                f"Свободно {_gb(vm.available)} ГБ.")


@tool("disk_usage", "Сколько места на диске", {"drive": "буква диска, например C (необязательно)"})
def disk_usage(drive: str = "") -> Reply:
    import psutil
    letter = re.sub(r"[^A-Za-zА-Яа-я]", "", drive or "") or os.environ.get("SystemDrive", "C:").rstrip(":")
    letter = letter[:1].upper()
    path = f"{letter}:\\" if winapi.IS_WIN else "/"
    try:
        du = psutil.disk_usage(path)
    except OSError:
        return Reply(f"Диск {letter}: не нашёл.", ok=False)
    free_pct = 100 - du.percent
    return Reply(f"Диск {letter}: свободно {_gb(du.free)} ГБ из {_gb(du.total)} ГБ ({free_pct:.0f}%).")


@tool("top_processes", "Какие программы сильнее всего грузят процессор или память",
      {"by": "cpu | memory — по чему сортировать (по умолчанию cpu)"})
def top_processes(by: str = "cpu") -> Reply:
    import psutil
    by = "memory" if str(by).lower() in ("memory", "mem", "ram", "память", "озу") else "cpu"
    names = {}
    for p in psutil.process_iter(["pid", "name"]):
        try:
            names[p.pid] = p.info.get("name") or "?"
            if by == "cpu":
                p.cpu_percent(None)                          # первый замер всегда 0 — это только «прайминг»
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
            continue
    if by == "cpu":
        time.sleep(0.35)
    rows: list[tuple[float, str]] = []
    for p in psutil.process_iter(["pid"]):
        pid = p.info.get("pid")
        name = names.get(pid)
        if not name or name.lower() in ("system idle process", "system"):
            continue
        try:
            val = p.cpu_percent(None) if by == "cpu" else p.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
            continue
        rows.append((val, name))
    if not rows:
        return Reply("Не удалось получить список процессов.", ok=False)
    merged: dict[str, float] = {}                            # у процесса может быть много окон/потоков
    for val, name in rows:
        merged[name] = merged.get(name, 0.0) + val
    top = sorted(merged.items(), key=lambda kv: kv[1], reverse=True)[:5]
    top = [(name, val) for name, val in top if val > 0]
    if not top:
        return Reply("Компьютер почти не нагружен — заметно грузящих процессов нет.")
    if by == "cpu":
        lines = [f"{name} — {'<1%' if val < 1 else f'{val:.0f}%'}" for name, val in top]
    else:
        lines = [f"{name} — {_gb(val)} ГБ" for name, val in top]
    label = "памяти" if by == "memory" else "процессора"
    return Reply(f"Больше всего грузят по части {label}:", lines=lines)


# ─────────────────────────────────────────────────────────────────────────────
#  Заметки (простой список фактов, переживает перезапуск)
# ─────────────────────────────────────────────────────────────────────────────
def _notes_path():
    return data_dir() / "notes.json"


def _load_notes() -> list[str]:
    try:
        data = json.loads(_notes_path().read_text(encoding="utf-8"))
        return [str(x) for x in data] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_notes(notes: list[str]) -> None:
    try:
        _notes_path().write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


@tool("remember_note", "Запомнить заметку или факт (список хранится на диске)", {"text": "что запомнить"})
def remember_note(text: str) -> Reply:
    text = (text or "").strip()
    if not text:
        return Reply("Что запомнить?", ok=False)
    notes = _load_notes()
    notes.append(text)
    _save_notes(notes)
    return Reply("Запомнил.")


@tool("list_notes", "Показать все заметки")
def list_notes() -> Reply:
    notes = _load_notes()
    if not notes:
        return Reply("Заметок пока нет.")
    lines = [f"{i}. {t}" for i, t in enumerate(notes, 1)]
    return Reply(f"Заметок: {len(notes)}.", lines=lines)


@tool("forget_note", "Удалить одну заметку по номеру или все сразу",
      {"n": "номер заметки (с единицы), либо слово «все»"})
def forget_note(n: str) -> Reply:
    notes = _load_notes()
    if not notes:
        return Reply("Заметок и так нет.")
    spec = str(n).strip().lower()
    if spec in ("все", "всё", "all", ""):
        _save_notes([])
        return Reply(f"Стёр {plural(len(notes), ('заметку', 'заметки', 'заметок'))}.")
    try:
        i = int(spec)
    except ValueError:
        return Reply("Какую заметку удалить — назовите номер или скажите «все».", ok=False)
    if not 1 <= i <= len(notes):
        return Reply("Нет такой заметки.", ok=False)
    removed = notes.pop(i - 1)
    _save_notes(notes)
    return Reply(f"Удалил: «{removed}».")


# ─────────────────────────────────────────────────────────────────────────────
#  Компьютер и сеть: аптайм, IP, интернет, проводник
# ─────────────────────────────────────────────────────────────────────────────
@tool("uptime", "Сколько времени работает компьютер с последней загрузки")
def uptime() -> Reply:
    import psutil
    sec = int(time.time() - psutil.boot_time())
    days, rem = divmod(sec, 86400)
    parts = []
    if days:
        parts.append(plural(days, ("день", "дня", "дней")))
    if rem >= 60 or not days:
        parts.append(fmt_duration(rem))
    return Reply("Компьютер работает " + " ".join(parts) + ".")


@tool("local_ip", "Локальный IP-адрес компьютера в сети")
def local_ip() -> Reply:
    import socket
    ip = ""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))          # UDP: пакет не уходит, просто выбирается интерфейс
        ip = s.getsockname()[0]
    except OSError:
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            ip = ""
    finally:
        s.close()
    if not ip or ip.startswith("127."):
        return Reply("Не удалось определить адрес — похоже, нет подключения к сети.", ok=False)
    return Reply(f"Локальный адрес: {ip}.")


@tool("check_internet", "Проверить, есть ли подключение к интернету")
def check_internet() -> Reply:
    import socket
    for host in (("1.1.1.1", 53), ("8.8.8.8", 53)):
        try:
            t0 = time.time()
            with socket.create_connection(host, timeout=2.5):
                ms = int((time.time() - t0) * 1000)
            return Reply(f"Интернет есть, отклик около {ms} миллисекунд.")
        except OSError:
            continue
    return Reply("Интернета нет — не удалось связаться ни с одним сервером.", ok=False)


@tool("restart_explorer", "Перезапустить проводник Windows (если завис рабочий стол или панель задач)",
      danger=True, confirm="Перезапустить проводник? Открытые окна папок закроются.")
def restart_explorer() -> Reply:
    winapi._need_win()
    winapi.run_hidden(["taskkill", "/F", "/IM", "explorer.exe"], timeout=8)
    time.sleep(0.8)
    winapi.start_detached(["explorer.exe"])
    return Reply("Проводник перезапущен.")
