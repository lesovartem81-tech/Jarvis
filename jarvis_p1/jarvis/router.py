"""Маршрутизатор команд.

1. Быстрые правила — частые команды выполняются мгновенно, без ИИ.
2. Всё остальное уходит в локальную модель (Ollama), которая выбирает инструменты.
3. Опасные действия требуют подтверждения «да / нет».
"""
from __future__ import annotations

import difflib
import logging
import re
from collections import deque
from datetime import datetime
from typing import Callable, Optional

from . import tools
from .calc import calculate, format_result
from .llm import LLMError, OllamaClient
from .nlp import (best_match, extract_number, is_no, is_yes, normalize, parse_duration, parse_keys,
                  strip_wake, translit)
from .reply import Reply

log = logging.getLogger("jarvis.router")

HELP_LINES = [
    "Программы и сайты: «открой Chrome», «запусти Telegram», «открой youtube.com»",
    "Окна: «сверни», «разверни», «закрой», «прижми влево», «покажи рабочий стол»",
    "Звук и экран: «громкость 30», «потише», «яркость 60», «тёмная тема»",
    "Файлы и поиск: «найди файл отчёт», «загугли погоду», «включи на ютубе музыку»",
    "Ввод: «набери привет, как дела», «нажми контрол с», «что в буфере»",
    "Таймеры: «таймер на 5 минут», «напомни через час позвонить»",
    "Модель ИИ: «список моделей», «смени модель на llama3», «какая сейчас модель»",
    "Система: «загрузка процессора», «сколько памяти свободно», «что грузит компьютер»",
    "Сеть и сервис: «есть ли интернет», «мой ip адрес», «аптайм», «перезапусти проводник»",
    "Заметки: «запомни купить молоко», «какие заметки», «удали заметку 1»",
    "Счёт: «сколько будет 25 умножить на 4», «20 процентов от 350», «корень из 144»",
    "Компьютер и сеть: «сколько работает компьютер», «какой у меня ip», «проверь интернет»",
    "Системные утилиты: «открой реестр», «диспетчер устройств», «службы», «повершелл от администратора»",
    "Питание: «заблокируй», «перезагрузи», «выключи компьютер»",
    "Если что-то зависло: «хром завис», «принудительно заверши процесс», «очисти корзину»",
    "Остальное — просто спросите, отвечу с помощью локальной модели.",
]

SHORTCUTS = {
    "копируй": "ctrl+c", "скопируй": "ctrl+c", "вставь": "ctrl+v", "вырежи": "ctrl+x",
    "выделить все": "ctrl+a", "выдели все": "ctrl+a", "отмени действие": "ctrl+z", "верни действие": "ctrl+y",
    "сохрани": "ctrl+s", "новая вкладка": "ctrl+t", "закрой вкладку": "ctrl+w", "обнови": "f5",
    "обнови страницу": "f5", "следующая вкладка": "ctrl+tab", "предыдущая вкладка": "ctrl+shift+tab",
    "найди на странице": "ctrl+f", "печать": "ctrl+p", "переименуй": "f2", "энтер": "enter",
    "подтверди": "enter", "эскейп": "esc", "новое окно": "ctrl+n", "перейди назад": "alt+left",
    "открой диспетчер задач": "ctrl+shift+esc", "открой буфер обмена": "win+v",
    "открой эмодзи": "win+.", "поиск": "win+s", "открой пуск": "win", "уведомления": "win+n",
    "быстрые настройки": "win+a", "виджеты": "win+w",
}

_SIDE = {
    "left": r"\bлев\w*|влево|налево|слева",
    "right": r"\bправ\w*|вправо|направо|справа",
    "top": r"\bверх\w*|вверх|сверху",
    "bottom": r"\bниз\w*|\bнижн\w*|вниз|снизу",
}


def _side(n: str) -> Optional[str]:
    has = {k: bool(re.search(v, n)) for k, v in _SIDE.items()}
    v = "top" if has["top"] else "bottom" if has["bottom"] else ""
    h = "left" if has["left"] else "right" if has["right"] else ""
    return (v + h) or None


def _greeting() -> str:
    h = datetime.now().hour
    part = "Доброе утро" if 5 <= h < 12 else "Добрый день" if 12 <= h < 18 else "Добрый вечер" if h < 23 else "Доброй ночи"
    return f"{part}. Чем могу помочь?"


class Router:
    def __init__(self, cfg, llm: Optional[OllamaClient] = None,
                 executor: Optional[Callable[..., Reply]] = None,
                 on_model_change: Optional[Callable[[str], None]] = None):
        self.cfg = cfg
        self.llm = llm
        self.execute = executor or tools.call
        self.on_model_change = on_model_change or (lambda _name: None)
        self.pending: Optional[tuple[str, dict]] = None
        self.history: deque = deque(maxlen=6)

    # ── публичный вход ───────────────────────────────────────────────────────
    def handle(self, raw: str) -> Reply:
        found, text = strip_wake(raw)
        text = text.strip()
        if not text:
            return Reply("Слушаю.", silent=True)
        n = normalize(text)

        if self.pending:
            name, args = self.pending
            self.pending = None
            if is_yes(n):
                return self._run(name, args, confirmed=True)
            if is_no(n):
                return Reply("Отменено.")

        try:
            r = self._rules(text, n)
        except Exception as e:                       # noqa: BLE001
            log.exception("Ошибка правила")
            return Reply(f"Не получилось: {e}", ok=False)
        if r is not None and not (r.unresolved and self.llm):
            return r
        fallback = r
        llm_reply = self._ask_llm(text)
        if llm_reply is None and fallback is not None:
            return fallback
        return llm_reply or Reply("Не понял команду. Скажите «что умеешь», чтобы узнать, чем могу помочь.",
                                  ok=False)

    # ── запуск инструмента ───────────────────────────────────────────────────
    def _run(self, name: str, args: dict, confirmed: bool = False) -> Reply:
        t = tools.REGISTRY.get(name)
        if t and t.danger and not confirmed:
            self.pending = (name, args)
            return Reply(f"{t.confirm_text or 'Подтвердите'} Скажите «да» или «нет».", confirm=True)
        return self.execute(name, **args)

    # ── быстрые правила ──────────────────────────────────────────────────────
    def _rules(self, raw: str, n: str) -> Optional[Reply]:
        run = self._run

        # — общение и служебное
        if re.fullmatch(r"(привет|здравствуй|здравствуйте|хай|hello|hi|добрый день|доброе утро|добрый вечер)( джарвис)?", n):
            return Reply(_greeting())
        if re.search(r"\b(спасибо|благодарю|thanks|thank you)\b", n) and len(n.split()) <= 4:
            return Reply("Всегда пожалуйста.")
        if re.fullmatch(r"(тут|здесь|на связи|джарвис|ты тут)", n):
            return Reply("К вашим услугам.")
        if re.fullmatch(r"(что умеешь|помощь|help|список команд|команды|как пользоваться|что ты умеешь)", n):
            return Reply("Вот что я умею.", lines=HELP_LINES)

        # — аптайм, IP, интернет, проводник (до «времени», иначе «сколько времени работает» уйдёт в часы)
        if re.search(r"сколько (времени )?работает (компьютер|пк|система)|аптайм|uptime|"
                     r"как давно (включен|запущен|работает) (компьютер|пк)", n):
            return run("uptime", {})
        if re.search(r"(какой|покажи|скажи) (у меня |мой )?(локальный )?(ip|айпи)( адрес)?|мой (ip|айпи)", n):
            return run("local_ip", {})
        if re.search(r"(есть|работает|проверь) (ли )?интернет|проверь (соединение|подключение)|"
                     r"(инет|интернет) (есть|работает)", n):
            return run("check_internet", {})
        if re.search(r"перезапусти проводник|перезагрузи проводник|проводник завис", n):
            return run("restart_explorer", {})

        # — время и дата
        if re.search(r"который час|сколько времени|скажи время|время сейчас|текущее время|сколько сейчас времени", n):
            return run("get_time", {"kind": "time"})
        if re.search(r"какое (сегодня )?число|какая (сегодня )?дата|какой (сегодня )?день|какое сегодня", n):
            return run("get_time", {"kind": "date"})

        # — калькулятор (полностью локально, без обращения к ИИ)
        result = calculate(raw)
        if result is not None:
            return Reply(format_result(result))

        # — результаты поиска файлов: «открой первый»
        m = re.fullmatch(r"(?:открой|открыть|запусти)\s+(первый|второй|третий|четвертый|пятый|шестой|[1-6])(?:\s+файл)?", n)
        if m and tools.STATE.last_results:
            order = {"первый": 1, "второй": 2, "третий": 3, "четвертый": 4, "пятый": 5, "шестой": 6}
            k = m.group(1)
            return run("open_result", {"n": order.get(k) or int(k)})

        # — питание
        if re.fullmatch(r"(заблокируй|заблокировать|блокировка)( компьютер| экран| пк| windows)?", n):
            return run("lock_screen", {})
        if re.search(r"отмени (выключение|перезагрузку|перезагрузка)", n):
            return run("cancel_shutdown", {})
        if re.search(r"^(усыпи|засыпай|спящий режим|режим сна|переведи в сон|в спящий режим)", n):
            return run("sleep_pc", {})
        if re.fullmatch(r"(выключи|отключи|заверши работу|выруби)( компьютер| пк| систему| windows| винду)?", n) and \
                re.search(r"компьютер|пк|систему|windows|винду|заверши работу", n):
            return run("shutdown_pc", {})
        if re.fullmatch(r"(перезагрузи|перезагрузка|рестарт|перезапусти)( компьютер| пк| систему| windows| винду)?", n):
            return run("restart_pc", {})

        # — тема
        if re.search(r"(темн\w*|светл\w*)\s+(тема|тему|темы|режим|оформление)|(тема|режим)\s+(темн\w*|светл\w*)", n):
            return run("set_theme", {"mode": "dark" if "темн" in n else "light"})

        # — настройки Windows
        if re.match(r"^(открой |покажи |зайди в |перейди в )?(настройки|параметры)( \w+)*$", n) and n not in ("настройки", "параметры"):
            return run("open_settings", {"page": n})

        # — модель Ollama
        if re.search(r"какие модели|список моделей|доступные модели|какие есть модели", n):
            return self._list_models()
        if re.fullmatch(r"(какая|какую) (сейчас )?модел[ьи]( ты| у тебя)?( используешь| стоит| сейчас)?", n) or \
                n in ("текущая модель", "модель сейчас", "что за модель"):
            return self._current_model()
        m = re.match(r"^(?:смени|поменяй|переключи(?:сь)?|используй|поставь|выбери|загрузи)\s+"
                     r"(?:на\s+)?модель(?:\s+(?:на|для)\s+)?\s*(.+)$", n)
        if m:
            return self._change_model(m.group(1).strip())

        # — громкость / звук
        if re.search(r"громкост|звук|громч|тише|потише|погромч|mute|заглуши", n) and not re.search(r"настройк|параметр|микшер", n):
            r = self._volume(n)
            if r:
                return r

        # — яркость
        if re.search(r"яркост|ярче|темнее|потемнее|затемни|поярче", n):
            num = extract_number(n)
            if re.search(r"ярче|поярче|прибав|добав|увелич|больше|повысь", n):
                return run("change_brightness", {"delta": num or 15})
            if re.search(r"темнее|потемнее|затемни|убав|уменьш|меньше|понизь|сниз", n):
                return run("change_brightness", {"delta": -(num or 15)})
            if num is not None:
                return run("set_brightness", {"percent": num})
            if re.search(r"максимум|на полную", n):
                return run("set_brightness", {"percent": 100})

        # — окна
        if re.fullmatch(r"(покажи рабочий стол|показать рабочий стол|сверни все( окна)?|скрой все окна|рабочий стол)", n):
            return run("show_desktop", {})
        if re.fullmatch(r"(сверни|свернуть|минимизируй|спрячь)( это| текущее| активное| его)?( окно)?", n):
            return run("window_action", {"action": "minimize"})
        if re.fullmatch(r"(разверни|развернуть|максимизируй|на весь экран|во весь экран)( это| текущее| его)?( окно)?( на весь экран)?", n):
            return run("window_action", {"action": "maximize"})
        if re.fullmatch(r"(восстанови|нормальный размер)( это| текущее| его)?( окно)?( размер)?", n):
            return run("window_action", {"action": "restore"})
        if re.fullmatch(r"(закрой|закрыть)( это| его| текущее| активное)?( окно| программу| приложение)?", n):
            return run("window_action", {"action": "close"})
        if re.search(r"(на|в)\s+(друг\w+|втор\w+|след\w+|сосед\w+)\s+(монитор|экран)", n):
            return run("move_to_next_monitor", {})
        if not re.match(r"(закрой|закрыть|сверни|разверни|переключись|перейди|открой|запусти|найди)", n) and \
                (re.search(r"\b(прижми|перемести|положи|закрепи|сдвинь|размести|разместить|окно|переставь|придвинь)\b", n)
                 or re.search(r"половин|угол", n)):
            where = _side(n)
            if where:
                return run("snap_window", {"where": where})
        if re.search(r"какие окна|список окон|что открыто|какие программы открыты|покажи окна", n):
            return run("list_windows", {})

        # — медиа
        if re.fullmatch(r"(пауза|поставь на паузу|продолжи|играй|воспроизведи|запусти музыку|включи музыку|"
                        r"поставь музыку|play|pause)", n) or \
                re.search(r"(сними|убери|сними с)\s+паузы|продолжи (музыку|песню|трек|воспроизведение)", n):
            return run("media", {"action": "playpause"})
        if re.search(r"(выключи|останови|стоп|заткни|выруби|прекрати|хватит)\s*"
                     r"(музык\w*|песн\w*|трек\w*|плеер\w*|воспроизведени\w*)|"
                     r"^(стоп|хватит музыки)$", n):
            return run("media", {"action": "stop"})
        if re.search(r"следующ\w+ (трек|песн\w+|композици\w+)|^(дальше|следующий|next)$|"
                     r"переключи (трек|песню)|(включи|поставь) следующ\w+", n):
            return run("media", {"action": "next"})
        if re.search(r"предыдущ\w+ (трек|песн\w+|композици\w+)|прошл\w+ (трек|песн\w+)|"
                     r"^(предыдущий|previous)$|(включи|поставь) предыдущ\w+", n):
            return run("media", {"action": "prev"})

        # — скриншот
        if re.search(r"скриншот|снимок экрана|скрин\b|screenshot", n):
            full = re.search(r"весь экран|целиком|сохрани|полный", n)
            return run("screenshot", {"mode": "full" if full else "region"})

        # — таймеры
        if re.search(r"таймер|напомни|будильник|засеки|remind", n):
            return self._timer(raw, n)

        # — заметки
        m = re.match(r"^запомни\s+(?:что\s+)?(.+)$", raw.strip(), re.I | re.S)
        if m:
            return run("remember_note", {"text": m.group(1).strip()})
        if re.search(r"что (я просил|ты) запомнил|список заметок|мои заметки|покажи заметки|какие заметки", n):
            return run("list_notes", {})
        m = re.match(r"^(?:удали|сотри|забудь)\s+заметку\s+(.+)$", n)
        if m:
            return run("forget_note", {"n": m.group(1).strip()})
        if re.fullmatch(r"(сотри|удали|очисти)\s+(все\s+)?заметки", n):
            return run("forget_note", {"n": "все"})

        # — система: процессор, память, диск, процессы
        if re.search(r"что грузит (компьютер|систему|процессор)|какие программы грузят|топ процессов|"
                     r"что (ест|жрёт|кушает) (память|процессор|озу)", n):
            by = "memory" if re.search(r"память|озу", n) else "cpu"
            return run("top_processes", {"by": by})
        if re.search(r"загрузка процессора|как(?:ой)? процессор|сколько грузит(?:ся)? процессор|нагрузка на "
                     r"процессор|процессор занят", n):
            return run("cpu_usage", {})
        if re.search(r"сколько (свободно )?памяти|загрузка памяти|сколько озу|память свободна|сколько занято "
                     r"памяти", n):
            return run("memory_usage", {})
        if re.search(r"сколько места на диске|свободно на диске|место на диске|диск заполнен|сколько диска "
                     r"свободно", n):
            dm = re.search(r"диске?\s+([a-zа-я])\b", n)
            return run("disk_usage", {"drive": dm.group(1) if dm else ""})
        if re.search(r"сколько (компьютер |система )?работает без перезагрузки|аптайм|uptime|"
                     r"сколько времени (компьютер|система) работает|давно ли (включен|включён)", n):
            return run("uptime", {})
        if re.search(r"(мой |какой )?(локальный )?ip[\s-]?адрес|какой у меня ip|покажи ip", n):
            return run("local_ip", {})
        if re.search(r"есть ли интернет|проверь интернет|работает ли интернет|есть ли (сеть|связь)|"
                     r"проверь (сеть|соединение)", n):
            return run("check_internet", {})
        if re.search(r"перезапусти проводник|перезагрузи проводник|завис(?:ла|ли)? панель задач|"
                     r"завис(?:ла|ли)? рабочий стол|не работает рабочий стол", n):
            return run("restart_explorer", {})

        # — буфер обмена
        if re.search(r"что в буфере|прочитай буфер|покажи буфер|что скопировано", n):
            return run("clipboard_get", {})
        m = re.match(r"^скопируй в буфер\s+(.+)$", raw.strip(), re.I | re.S)
        if m:
            return run("clipboard_set", {"text": m.group(1).strip()})

        # — ввод текста и клавиши
        m = re.match(r"^(?:напиши|набери|напечатай|продиктуй|введи|диктуй|type)\s+(.+)$", raw.strip(), re.I | re.S)
        if m:
            return run("type_text", {"text": m.group(1).strip()})
        if n in SHORTCUTS:
            return run("press_keys", {"keys": SHORTCUTS[n]})
        m = re.match(r"^(?:нажми|нажать|press)\s+(.+)$", n)
        if m:
            keys = parse_keys(m.group(1))
            if keys:
                return run("press_keys", {"keys": keys})
            return Reply("Не понял, какие клавиши нажать.", ok=False)

        # — поиск
        m = re.match(r"^(?:найди|поищи|найти|ищи)\s+(?:мне\s+)?(?:файл\w*|документ\w*|папк\w+|презентаци\w+|фото|картинк\w+)\s+(.+)$", n)
        if m:
            return run("find_files", {"query": m.group(1)})
        m = re.match(r"^(?:включи|найди|поищи|запусти|открой)\s+(.+?)\s+(?:на|в)\s+(?:ютубе|ютуб|youtube)$", raw.strip(), re.I)
        if m:
            return run("youtube_search", {"query": m.group(1)})
        m = re.match(r"^(?:включи|найди|поищи|запусти)\s+(?:на|в)\s+(?:ютубе|ютуб|youtube)\s+(.+)$", raw.strip(), re.I)
        if m:
            return run("youtube_search", {"query": m.group(1)})
        m = re.match(r"^(?:найди|поищи|загугли|погугли|гугли|search(?: for)?|google)\s+(?:в\s+(?:интернете|гугле|сети)\s+)?(.+)$", raw.strip(), re.I)
        if m:
            return run("web_search", {"query": m.group(1).strip()})

        # — переключение на окно
        m = re.match(r"^(?:переключись|переключи|перейди|вернись|покажи|активируй|switch to)\s+(?:на|в|к|to)?\s*(.+)$", n)
        if m:
            r = run("switch_window", {"title": m.group(1)})
            if r.ok:
                return r

        # — запуск программ, сайтов, папок
        m = re.match(r"^(?:открой|открыть|запусти|запустить|запуск|включи|open|launch|start|run)\s+(.+)$", raw.strip(), re.I | re.S)
        if m:
            r = run("open_target", {"query": m.group(1).strip()})
            if r.ok or not re.match(r"^включи", n):
                return r
            r.unresolved = True
            return r

        # — принудительное завершение зависшей программы
        m = re.match(r"^(?:принудительно закрой|принудительно заверши|убей насильно|"
                     r"убей принудительно|force close|force kill)\s+(?:программу\s+|процесс\s+)?(.+)$", n)
        if m:
            return run("force_close_app", {"name": m.group(1)})
        if re.search(r"(завис\w*|не отвечает|не закрывается)", n):
            m2 = re.match(r"^(.+?)\s+(завис\w*|не отвечает|не закрывается)", n)
            if m2:
                return run("force_close_app", {"name": m2.group(1)})

        # — закрыть программу по названию
        m = re.match(r"^(?:закрой|закрыть|выключи|заверши|останови|убей)\s+(?:программу\s+|приложение\s+|окно\s+|процесс\s+)?(.+)$", n)
        if m:
            r = run("close_app", {"name": m.group(1)})
            if r.ok:
                return r
            return r

        # — корзина
        if re.search(r"очисти(?:ть)? корзину|опустоши(?:ть)? корзину|удали(?:ть)? файлы из корзины", n):
            return run("empty_recycle_bin", {})
        return None

    # ── модель Ollama ────────────────────────────────────────────────────────
    def _list_models(self) -> Reply:
        if not self.llm:
            return Reply("Ollama выключена в настройках.", ok=False)
        try:
            models = self.llm.models()
        except LLMError as e:
            return Reply(str(e), ok=False)
        if not models:
            return Reply("В Ollama не установлено ни одной модели. Выполните: ollama pull <модель>", ok=False)
        cur = self.cfg["ollama"].get("model", "")
        lines = [("→ " if m == cur else "  ") + m for m in models]
        return Reply(f"Установлено моделей: {len(models)}.", lines=lines)

    def _current_model(self) -> Reply:
        cur = self.cfg["ollama"].get("model", "")
        if not cur:
            return Reply("Модель не выбрана.", ok=False)
        return Reply(f"Сейчас использую модель {cur}.")

    def _model_match(self, query: str, models: list[str]) -> tuple[Optional[str], float]:
        """Нечёткий подбор модели: русские названия («лама», «квен») часто приходят с падежным
        окончанием («на ламу», «квеном»), а сами имена моделей — составные («llama3.1:8b»,
        «qwen2.5:7b»), поэтому обычного best_match() по всей строке недостаточно."""
        q = query.lower().strip().strip(".,!?")
        qt = translit(q)
        cands = {q, qt}
        for cand in (q, qt):                                  # усекаем падежные окончания на 1–2 буквы
            for cut in (1, 2):
                if len(cand) - cut >= 3:
                    cands.add(cand[:-cut])
        best_name, best_s = None, 0.0
        for name in models:
            low = name.lower()
            family = re.match(r"[a-z]+", re.split(r"[:]", low)[0])
            family = family.group(0) if family else low
            s = 0.0
            for cand in cands:
                if not cand:
                    continue
                if cand == low or cand == family:
                    s = 1.0
                    break
                if cand in low or family.startswith(cand) or cand.startswith(family):
                    s = max(s, 0.86)
                s = max(s, difflib.SequenceMatcher(None, cand, family).ratio() * 0.9)
            if s > best_s:
                best_name, best_s = name, s
        # обычный сопоставитель — как запасной вариант (вдруг имя написано почти точно)
        alt_name, alt_s = best_match(query, models)
        if alt_s > best_s:
            return alt_name, alt_s
        return best_name, best_s

    def switch_model(self, query: str) -> Reply:
        """Меняет активную модель Ollama. query — точное имя или его часть («ллама», «gemma»…)."""
        query = (query or "").strip()
        if not query:
            return Reply("Какую модель поставить?", ok=False)
        if not self.llm:
            return Reply("Ollama выключена в настройках.", ok=False)
        try:
            models = self.llm.models()
        except LLMError as e:
            return Reply(str(e), ok=False)
        if not models:
            return Reply("В Ollama не установлено ни одной модели. Выполните: ollama pull <модель>", ok=False)
        exact = next((m for m in models if m.lower() == query.lower()
                     or m.lower() == query.lower() + ":latest"), None)
        name, s = (exact, 1.0) if exact else self._model_match(query, models)
        if not name or s < 0.45:
            lines = [f"  {m}" for m in models]
            return Reply(f"Не нашёл модель «{query}». Вот что установлено:", lines=lines, ok=False)
        self.cfg["ollama"]["model"] = name
        self.cfg.save()
        self.llm._model = None
        try:
            self.on_model_change(name)
        except Exception:                                    # noqa: BLE001
            log.exception("on_model_change")
        return Reply(f"Переключился на {name}.")

    def _change_model(self, query: str) -> Reply:
        return self.switch_model(query)

    # ── громкость ────────────────────────────────────────────────────────────
    def _volume(self, n: str) -> Optional[Reply]:
        run = self._run
        num = extract_number(n)
        if re.search(r"без звука|выключи звук|отключи звук|заглуши|mute|отключи громкость|выруби звук", n):
            return run("mute", {"state": "on"})
        if re.search(r"включи звук|верни звук|unmute|включи громкость|со звуком|включи обратно звук", n):
            return run("mute", {"state": "off"})
        if re.search(r"максимум|на полную|на все|на сто", n):
            return run("set_volume", {"percent": 100})
        if re.search(r"минимум", n):
            return run("set_volume", {"percent": 0})
        if re.search(r"пополам|половин", n):
            return run("set_volume", {"percent": 50})
        up = re.search(r"громч|погромч|прибав|добав|увелич|подними|повысь|больше", n)
        down = re.search(r"тише|потише|убав|уменьш|сниз|понизь|меньше|приглуши", n)
        if up:
            return run("change_volume", {"delta": num or 10})
        if down:
            return run("change_volume", {"delta": -(num or 10)})
        if num is not None:
            return run("set_volume", {"percent": num})
        return None

    # ── таймеры ──────────────────────────────────────────────────────────────
    def _timer(self, raw: str, n: str) -> Reply:
        run = self._run
        if re.search(r"(отмени|останови|сбрось|удали|выключи)", n):
            return run("cancel_timers", {})
        if re.search(r"какие таймеры|сколько осталось|список таймеров", n):
            return run("list_timers", {})
        sec = parse_duration(n)
        if sec <= 0:
            if "будильник" in n:
                return Reply("Будильник по времени пока не умею. Скажите «через 30 минут».", ok=False)
            return Reply("На сколько поставить таймер?", ok=False)
        label = ""
        if "напомни" in n:
            rest = re.sub(r"^.*?напомни\s*", "", n)
            rest = re.sub(r"(через\s+)?(\d+|[а-я]+(?:\s[а-я]+)?)\s*(секунд\w*|сек|минут\w*|мин|час\w*)\s*", " ", rest)
            rest = re.sub(r"\b(через|что|о|про|чтобы|полчаса|на)\b", " ", rest)
            label = re.sub(r"\s+", " ", rest).strip().capitalize()
        return run("set_timer", {"seconds": sec, "label": label})

    # ── ИИ ───────────────────────────────────────────────────────────────────
    # ── ИИ: разговорный режим и режим планирования действий ─────────────────
    # Разделены по совету из скриншота: у маленькой локальной модели (1–3B) отдельный,
    # простой промпт для болтовни работает надёжнее одного «на всё» промпта с полным
    # списком инструментов — именно из-за смешения этих двух режимов раньше бывало,
    # что модель на «как дела» возвращала пустой say с пустыми actions, и ответ
    # схлопывался в заглушку «Готово.» (баг: results был пуст, поэтому text_out
    # всегда падал на "Готово.", даже когда say просто был пустой строкой).
    _ACTION_VERBS = (
        "открой", "открыть", "закрой", "закрыть", "запусти", "запустить", "включи", "включить",
        "выключи", "выключить", "поставь", "поставить", "установи", "смени", "сменить", "переключи",
        "переключись", "найди", "найти", "поищи", "покажи", "показать", "сделай", "добавь", "удали",
        "удалить", "сотри", "запомни", "напиши", "набери", "нажми", "нажать", "напечатай", "продиктуй",
        "заблокируй", "перезагрузи", "выруби", "заверши", "останови", "сверни", "разверни", "прижми",
        "скопируй", "вставь", "загугли", "погугли", "запомнить", "очисти", "опустоши",
        "проверь", "перезапусти", "посчитай", "вычисли",
    )

    def _looks_actionable(self, n: str) -> bool:
        """Дёшево (без ИИ) отличаем «похоже на команду» от «похоже на разговор», чтобы выбрать
        подходящий промпт. Ложноотрицательный случай не страшен — Джарвис просто ответит
        текстом вместо действия; все реально известные команды и так уже отловлены в _rules()
        до того, как дело доходит до ИИ."""
        words = n.split()
        if not words:
            return False
        if words[0] in self._ACTION_VERBS:
            return True
        return any(f" {v} " in f" {n} " for v in self._ACTION_VERBS)

    def _ask_llm(self, text: str) -> Optional[Reply]:
        if not self.llm or not self.cfg["ollama"].get("enabled", True):
            return None
        if self._looks_actionable(normalize(text)):
            return self._ask_planner(text)
        return self._ask_chat(text)

    def _llm_error_reply(self, e: LLMError) -> Reply:
        log.warning("LLM: %s (%s)", e, e.kind)
        hints = {
            "offline": "Не понял команду, а локальная модель не отвечает. Запустите Ollama.",
            "no_model": str(e),
            "timeout": "Модель думает слишком долго. Попробуйте модель поменьше.",
        }
        return Reply(hints.get(e.kind, "Не понял команду. ИИ вернул ошибку."), ok=False)

    def _ask_chat(self, text: str) -> Reply:
        """Обычный разговор — простой текстовый ответ, без JSON и без списка инструментов."""
        try:
            answer = self.llm.chat(text, list(self.history))
        except LLMError as e:
            return self._llm_error_reply(e)
        reply = Reply(answer)
        self.history.append((text, reply.text))
        return reply

    def _ask_planner(self, text: str) -> Reply:
        """Похоже на команду — просим модель выбрать инструмент(ы) из известного списка."""
        try:
            plan = self.llm.plan(text, list(self.history))
        except LLMError as e:
            return self._llm_error_reply(e)
        say = plan["say"]
        results: list[Reply] = []
        for a in plan["actions"][:4]:
            r = self._run(a["tool"], a["args"])
            if r.confirm:
                return r
            results.append(r)
            if not r.ok:
                break
        if any(not r.ok for r in results):
            bad = next(r for r in results if not r.ok)
            reply = Reply(bad.text, ok=False)
        elif not results and not say:
            # ни действия, ни ответа — модель не справилась с этой формулировкой. Честно
            # просим переформулировать вместо того, чтобы показывать вводящую в заблуждение
            # заглушку «Готово.» (тут ничего готово не было).
            reply = Reply("Не понял команду, переформулируйте, пожалуйста.", ok=False)
        else:
            lines = [ln for r in results for ln in r.lines]
            text_out = say or results[-1].text
            reply = Reply(text_out, lines=lines, hide=any(r.hide for r in results) and not say,
                          silent=all(r.silent for r in results) and not say and bool(results))
        self.history.append((text, reply.text))
        return reply
