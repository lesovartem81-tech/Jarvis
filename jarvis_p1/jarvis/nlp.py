"""Разбор русской речи: нормализация, слово-активатор, числа, длительности, нечёткий поиск."""
from __future__ import annotations

import difflib
import re
from typing import Iterable, Optional

# ── слово-активатор ──────────────────────────────────────────────────────────
WAKE_VARIANTS = {"джарвис", "джарвиз", "жарвис", "жарвиз", "джервис", "джарви", "гарвис",
                 "ярвис", "чарвис", "jarvis", "джарвіс", "дарвис"}
PRE_WAKE = {"эй", "ой", "ок", "окей", "окэй", "хей", "слушай", "привет", "hey", "ok", "okay", "hi"}

FILLERS = {"пожалуйста", "плиз", "please", "будь", "добр", "добра", "ка", "давай", "можешь",
           "ты", "ну", "эй", "слушай", "мне"}


def _is_wake(w: str) -> bool:
    if w in WAKE_VARIANTS:
        return True
    if len(w) >= 5:
        r = max(difflib.SequenceMatcher(None, w, "джарвис").ratio(),
                difflib.SequenceMatcher(None, w, "jarvis").ratio())
        return r >= 0.8
    return False


def strip_wake(text: str) -> tuple[bool, str]:
    """('Эй, Джарвис, открой хром') → (True, 'открой хром')."""
    s = text.strip()
    for _ in range(3):
        m = re.match(r"^([A-Za-zА-Яа-яЁё]+)[\s,.:!\-–—]*", s)
        if not m:
            break
        w = m.group(1).lower().replace("ё", "е")
        rest = s[m.end():]
        if _is_wake(w):
            return True, rest.strip()
        if w in PRE_WAKE:
            s = rest
            continue
        break
    return False, text.strip()


def normalize(text: str) -> str:
    t = text.lower().replace("ё", "е")
    t = re.sub(r"[!?,;:\"«»()\[\]{}…]", " ", t)
    t = re.sub(r"\.(?=\s|$)", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return " ".join(w for w in t.split(" ") if w not in FILLERS)


# ── да / нет ─────────────────────────────────────────────────────────────────
_YES = {"да", "ага", "угу", "подтверждаю", "подтвердить", "конечно", "yes", "yeah", "ок", "окей",
        "выполняй", "делай", "давай", "верно", "точно"}
_NO = {"нет", "отмена", "отмени", "стоп", "no", "cancel", "неа", "не"}


def is_yes(n: str) -> bool:
    w = n.split()
    return bool(w) and w[0] in _YES


def is_no(n: str) -> bool:
    w = n.split()
    return bool(w) and w[0] in _NO


# ── числа ────────────────────────────────────────────────────────────────────
_UNITS = {"ноль": 0, "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
          "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
          "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
          "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
          "девятнадцать": 19}
_TENS = {"двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
         "семьдесят": 70, "восемьдесят": 80, "девяносто": 90}
_HUNDS = {"сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
          "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900}
_NUMWORDS = {**_UNITS, **_TENS, **_HUNDS}


def _read_number(tokens: list[str], i: int) -> Optional[tuple[int, int]]:
    """Читает число (цифрами или словами) с позиции i → (значение, следующая позиция)."""
    if i >= len(tokens):
        return None
    t = tokens[i]
    m = re.fullmatch(r"(\d+)%?", t)
    if m:
        return int(m.group(1)), i + 1
    if t in _NUMWORDS:
        total, j = 0, i
        while j < len(tokens) and tokens[j] in _NUMWORDS:
            total += _NUMWORDS[tokens[j]]
            j += 1
        return total, j
    return None


def extract_number(text: str) -> Optional[int]:
    tokens = text.split()
    for i in range(len(tokens)):
        r = _read_number(tokens, i)
        if r:
            return r[0]
    return None


_UNIT_SEC = (("секунд", 1), ("сек", 1), ("минут", 60), ("мин", 60), ("час", 3600), ("ч", 3600))


def parse_duration(text: str) -> int:
    """'через 5 минут', 'на полчаса', 'два часа тридцать минут' → секунды (0 — не нашли)."""
    t = text.replace("полтора часа", "90 минут").replace("полторы минуты", "90 секунд")
    t = re.sub(r"\bполчаса\b", "30 минут", t)
    tokens = t.split()
    total, i = 0, 0
    while i < len(tokens):
        r = _read_number(tokens, i)
        if r and r[1] < len(tokens):
            val, j = r
            unit = tokens[j]
            for prefix, mult in _UNIT_SEC:
                if unit.startswith(prefix):
                    total += val * mult
                    i = j + 1
                    break
            else:
                i += 1
            continue
        if tokens[i] in ("час", "минуту", "секунду") and (i == 0 or _read_number(tokens, i - 1) is None):
            total += {"час": 3600, "минуту": 60, "секунду": 1}[tokens[i]]
        i += 1
    return total


# ── транслит и нечёткий поиск ────────────────────────────────────────────────
_TR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
       "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
       "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh",
       "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"}


def translit(s: str) -> str:
    return "".join(_TR.get(c, c) for c in s.lower())


def score(query: str, name: str) -> float:
    q, n = query.lower().strip(), name.lower().strip()
    if not q or not n:
        return 0.0
    if q == n:
        return 1.0
    qt = translit(q)
    s = max(difflib.SequenceMatcher(None, q, n).ratio(),
            difflib.SequenceMatcher(None, qt, n).ratio())
    for cand in (q, qt):
        if len(cand) >= 3 and cand in n:
            s = max(s, 0.8 + min(0.15, len(cand) / len(n) * 0.15))
    return s


def best_match(query: str, names: Iterable[str]) -> tuple[Optional[str], float]:
    best, best_s = None, 0.0
    for n in names:
        s = score(query, n)
        if s > best_s:
            best, best_s = n, s
    return best, best_s


# ── клавиши голосом ──────────────────────────────────────────────────────────
KEY_WORDS = {
    "энтер": "enter", "ентер": "enter", "ввод": "enter", "enter": "enter",
    "эскейп": "esc", "escape": "esc", "esc": "esc", "таб": "tab", "tab": "tab",
    "пробел": "space", "space": "space", "делит": "delete", "delete": "delete",
    "бэкспейс": "backspace", "backspace": "backspace", "контрол": "ctrl", "ctrl": "ctrl",
    "контрл": "ctrl", "альт": "alt", "alt": "alt", "шифт": "shift", "shift": "shift",
    "винда": "win", "винду": "win", "win": "win", "виндовс": "win",
    "вверх": "up", "вниз": "down", "влево": "left", "вправо": "right",
    "хоум": "home", "энд": "end", "принтскрин": "prtsc", "эск": "esc",
    # буквы (как их произносят или как они лежат на русской раскладке)
    "а": "a", "с": "c", "си": "c", "в": "v", "ви": "v", "икс": "x", "х": "x", "зет": "z", "з": "z",
    "эй": "a", "эс": "s", "ти": "t", "т": "t", "даблю": "w", "эф": "f", "эн": "n", "ю": "y",
}


def parse_keys(text: str) -> Optional[str]:
    """'контрол шифт эск' → 'ctrl+shift+esc'."""
    parts = []
    for w in re.split(r"[\s+]+", text.strip().lower()):
        if not w or w in ("плюс", "и", "клавишу", "кнопку", "стрелку", "стрелка"):
            continue
        if w in KEY_WORDS:
            parts.append(KEY_WORDS[w])
        elif re.fullmatch(r"f\d{1,2}", w) or re.fullmatch(r"[a-z0-9]", w):
            parts.append(w)
        else:
            return None
    return "+".join(parts) if parts else None
