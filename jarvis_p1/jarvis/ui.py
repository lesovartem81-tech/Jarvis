"""Sci-fi интерфейс Jarvis на чистом Tkinter.

• Потокобезопасность: любой поток может вызывать публичные методы JarvisUI —
  команды попадают в очередь и выполняются в главном потоке (GUI не зависает и не падает).
• Состояния: IDLE / LISTENING / THINKING / SPEAKING / ERROR, живой индикатор микрофона,
  здоровье Vosk / Ollama / TTS, история диалога, текстовый ввод, кнопка микрофона,
  Voice Mode, окна «Настройки» и «Диагностика».
"""
from __future__ import annotations

import math
import queue
import re
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, ttk
from typing import Callable, Optional

# ── палитра ──────────────────────────────────────────────────────────────────
BG = "#04070d"
PANEL = "#08111c"
PANEL2 = "#0d1828"
LINE = "#16283f"
TEXT = "#e6f1ff"
MUTED = "#6b829f"
CYAN = "#38d9ff"
BLUE = "#3a7bff"
VIOLET = "#8b7cff"
GREEN = "#3ee6a0"
AMBER = "#ffb84d"
RED = "#ff5c7a"
OFF = "#33445c"

STATE_STYLE = {
    "IDLE": (BLUE, "ОЖИДАНИЕ"),
    "LISTENING": (GREEN, "СЛУШАЮ"),
    "THINKING": (AMBER, "ДУМАЮ"),
    "SPEAKING": (CYAN, "ГОВОРЮ"),
    "ERROR": (RED, "ОШИБКА"),
}
HEALTH_COLOR = {"ok": GREEN, "warn": AMBER, "err": RED, "off": OFF}


def mix(a: str, b: str, t: float) -> str:
    """Смешивает два #rrggbb: t=0 → a, t=1 → b."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(x + (y - x) * max(0.0, min(1.0, t))) for x, y in zip(ca, cb))


def pick_font(root, candidates, default="Segoe UI") -> str:
    have = {f.lower(): f for f in tkfont.families(root)}
    for c in candidates:
        if c.lower() in have:
            return have[c.lower()]
    return default


def rounded(x0, y0, x1, y1, r):
    return [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
            x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]


# ═════════════════════════════════════════════════════════════════════════════
#  Виджеты
# ═════════════════════════════════════════════════════════════════════════════
class Orb(tk.Canvas):
    """Анимированное «ядро» Jarvis: кольца, засечки, свечение, эквалайзер по уровню микрофона."""
    SIZE = 208

    def __init__(self, parent, bg=PANEL, on_click=None):
        super().__init__(parent, width=self.SIZE, height=self.SIZE, bg=bg, highlightthickness=0, bd=0,
                         cursor="hand2" if on_click else "")
        self.bg = bg
        self.state = "IDLE"
        self.color = BLUE
        self.level = 0.0
        self._lv = 0.0
        self._t0 = time.time()
        self._alive = True
        c = self.SIZE / 2
        self.glow = [self.create_oval(c, c, c, c, outline="", fill=bg) for _ in range(5)]
        self.ring = self.create_oval(c - 96, c - 96, c + 96, c + 96, outline=LINE, width=1)
        self.ticks = [self.create_line(c, c, c, c, width=1) for _ in range(72)]
        self.arcs = [self.create_arc(c - r, c - r, c + r, c + r, style="arc", width=w, start=0, extent=e)
                     for r, w, e in ((80, 3, 74), (68, 2, 110), (56, 2, 48))]
        self.bars = [self.create_line(c, c, c, c, width=2, capstyle="round") for _ in range(48)]
        self.core = self.create_oval(c - 20, c - 20, c + 20, c + 20, outline="", fill=BLUE)
        self.core_hi = self.create_oval(c - 9, c - 9, c + 9, c + 9, outline="", fill=TEXT)
        if on_click:
            self.bind("<Button-1>", lambda _e: on_click())
        self._tick()

    def set_state(self, state: str):
        self.state = state
        self.color = STATE_STYLE.get(state, STATE_STYLE["IDLE"])[0]

    def set_level(self, x: float):
        self.level = max(0.0, min(1.0, x))

    def destroy(self):
        self._alive = False
        super().destroy()

    def _tick(self):
        if not self._alive:
            return
        t = time.time() - self._t0
        c = self.SIZE / 2
        st, col = self.state, self.color
        speed = {"IDLE": 9, "LISTENING": 30, "THINKING": 160, "SPEAKING": 48, "ERROR": 3}.get(st, 9)
        self._lv += (self.level - self._lv) * 0.4
        if st == "IDLE":
            pulse = 0.5 + 0.5 * math.sin(t * 1.5)
            amp = 0.10
        elif st == "LISTENING":
            pulse = min(1.0, 0.25 + self._lv * 1.6)
            amp = 0.15 + self._lv
        elif st == "THINKING":
            pulse = 0.5 + 0.5 * math.sin(t * 7)
            amp = 0.25
        elif st == "SPEAKING":
            pulse = 0.5 + 0.5 * math.sin(t * 9) * math.sin(t * 3.3 + 1)
            amp = 0.55 + 0.3 * pulse
        else:
            pulse = 0.5 + 0.5 * math.sin(t * 14) * (1 if int(t * 3) % 2 == 0 else 0.3)
            amp = 0.05
        r0 = 21 + 9 * pulse
        for i, g in enumerate(self.glow):
            r = r0 * (1.5 + i * 0.62)
            self.coords(g, c - r, c - r, c + r, c + r)
            self.itemconfigure(g, fill=mix(self.bg, col, (0.20 + 0.16 * pulse) / (i + 1.3)))
        self.coords(self.core, c - r0, c - r0, c + r0, c + r0)
        self.itemconfigure(self.core, fill=col)
        rh = r0 * 0.42
        self.coords(self.core_hi, c - rh, c - rh, c + rh, c + rh)
        self.itemconfigure(self.core_hi, fill=mix(col, "#ffffff", 0.75))

        a1 = (t * speed) % 360
        for i, tk_id in enumerate(self.ticks):
            ang = math.radians(i * 5 + a1)
            long = i % 6 == 0
            r_out, r_in = 96, 96 - (9 if long else 4)
            self.coords(tk_id, c + r_in * math.cos(ang), c + r_in * math.sin(ang),
                        c + r_out * math.cos(ang), c + r_out * math.sin(ang))
            self.itemconfigure(tk_id, fill=mix(self.bg, col, 0.70 if long else 0.28))
        a2 = (t * speed * 1.7) % 360
        for k, arc in enumerate(self.arcs):
            direction = -1 if k == 1 else 1
            self.itemconfigure(arc, start=(direction * a2 * (1 + 0.4 * k) + k * 120) % 360,
                               outline=mix(self.bg, col, 0.85 - 0.18 * k))
        for i, b in enumerate(self.bars):
            ang = math.radians(i * (360 / len(self.bars)) - 90)
            wob = 0.35 + 0.65 * abs(math.sin(t * 3.2 + i * 0.83) * math.cos(t * 1.7 + i * 0.31))
            ln = 2 + 20 * amp * wob
            r_in = 34
            self.coords(b, c + r_in * math.cos(ang), c + r_in * math.sin(ang),
                        c + (r_in + ln) * math.cos(ang), c + (r_in + ln) * math.sin(ang))
            self.itemconfigure(b, fill=mix(self.bg, col, 0.35 + 0.6 * min(1.0, amp * wob + 0.1)))
        self.after(33, self._tick)


class RoundButton(tk.Canvas):
    """Кнопка со скруглёнными краями; поддерживает иконки mic / send / stop."""

    def __init__(self, parent, text="", command=None, width=120, height=40, bg=PANEL, fill=PANEL2,
                 hover=None, fg=TEXT, outline=LINE, font=None, radius=12, icon=None, icon_size=None):
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.w, self.h, self.r = width, height, radius
        self.text, self.command, self.font, self.icon = text, command, font, icon
        self.icon_size = icon_size or int(min(width, height) * 0.42)
        self.fill, self.fg, self.outline = fill, fg, outline
        self.hover_fill = hover or mix(fill, "#ffffff", 0.08)
        self._hover = self._down = False
        self.enabled = True
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<ButtonPress-1>", lambda _e: self._set_down(True))
        self.bind("<ButtonRelease-1>", self._release)
        self._draw()

    def configure_style(self, fill=None, fg=None, outline=None, icon=None, text=None, hover=None):
        if fill is not None:
            self.fill = fill
            self.hover_fill = hover or mix(fill, "#ffffff", 0.10)
        if fg is not None:
            self.fg = fg
        if outline is not None:
            self.outline = outline
        if icon is not None:
            self.icon = icon
        if text is not None:
            self.text = text
        self._draw()

    def set_enabled(self, value: bool):
        self.enabled = value
        self.configure(cursor="hand2" if value else "arrow")
        self._draw()

    def _set_hover(self, v):
        self._hover = v
        self._draw()

    def _set_down(self, v):
        if self.enabled:
            self._down = v
            self._draw()

    def _release(self, e):
        was = self._down
        self._set_down(False)
        if was and self.enabled and 0 <= e.x <= self.w and 0 <= e.y <= self.h and self.command:
            self.command()

    def _draw(self):
        self.delete("all")
        fill = self.hover_fill if (self._hover and self.enabled) else self.fill
        if self._down:
            fill = mix(self.fill, "#000000", 0.25)
        fg = self.fg if self.enabled else MUTED
        self.create_polygon(rounded(1, 1, self.w - 1, self.h - 1, self.r), smooth=True, fill=fill,
                            outline=self.outline, width=1)
        cx, cy = self.w / 2, self.h / 2
        if self.icon:
            off = -(len(self.text) * 3.6) if self.text else 0
            self._draw_icon(cx + off, cy, self.icon_size, fg)
            if self.text:
                self.create_text(cx + self.icon_size * 0.7 + 4, cy, text=self.text, fill=fg, font=self.font,
                                 anchor="w")
        elif self.text:
            self.create_text(cx, cy, text=self.text, fill=fg, font=self.font)

    def _draw_icon(self, cx, cy, s, color):
        if self.icon == "mic":
            w = s * 0.34
            self.create_polygon(rounded(cx - w, cy - s * 0.5, cx + w, cy + s * 0.1, w), smooth=True,
                                fill=color, outline="")
            self.create_arc(cx - s * 0.55, cy - s * 0.30, cx + s * 0.55, cy + s * 0.48, style="arc",
                            start=200, extent=140, outline=color, width=2)
            self.create_line(cx, cy + s * 0.48, cx, cy + s * 0.68, fill=color, width=2)
            self.create_line(cx - s * 0.22, cy + s * 0.68, cx + s * 0.22, cy + s * 0.68, fill=color, width=2)
        elif self.icon == "stop":
            self.create_rectangle(cx - s * 0.4, cy - s * 0.4, cx + s * 0.4, cy + s * 0.4, fill=color, outline="")
        elif self.icon == "send":
            self.create_polygon(cx - s * 0.5, cy - s * 0.45, cx + s * 0.55, cy, cx - s * 0.5, cy + s * 0.45,
                                cx - s * 0.25, cy, fill=color, outline="")


class Switch(tk.Canvas):
    def __init__(self, parent, command: Callable[[bool], None], bg=PANEL, on_color=GREEN):
        super().__init__(parent, width=48, height=26, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.command, self.value, self.on_color = command, False, on_color
        self.bind("<Button-1>", lambda _e: self._toggle())
        self._draw()

    def _toggle(self):
        self.value = not self.value
        self._draw()
        self.command(self.value)

    def set(self, value: bool):
        self.value = bool(value)
        self._draw()

    def _draw(self):
        self.delete("all")
        col = self.on_color if self.value else OFF
        self.create_polygon(rounded(1, 1, 47, 25, 12), smooth=True, fill=mix(PANEL, col, 0.25), outline=col)
        x = 35 if self.value else 13
        self.create_oval(x - 8, 13 - 8, x + 8, 13 + 8, fill=col, outline="")


class LevelBar(tk.Canvas):
    """Сегментный индикатор уровня микрофона с удержанием пика."""

    def __init__(self, parent, width=250, height=12, bg=PANEL, segments=26):
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self.n, self.w, self.h = segments, width, height
        self.target = self.value = self.peak = 0.0
        gap = 2
        sw = (width - gap * (segments - 1)) / segments
        self.rects = [self.create_rectangle(i * (sw + gap), 0, i * (sw + gap) + sw, height, outline="",
                                            fill=LINE) for i in range(segments)]
        self._alive = True
        self._tick()

    def set(self, level: float):
        self.target = max(0.0, min(1.0, level))

    def destroy(self):
        self._alive = False
        super().destroy()

    def _tick(self):
        if not self._alive:
            return
        self.value += (self.target - self.value) * (0.6 if self.target > self.value else 0.18)
        self.peak = max(self.value, self.peak - 0.02)
        active = int(self.value * self.n + 0.5)
        pk = int(self.peak * self.n)
        for i, r in enumerate(self.rects):
            f = i / max(1, self.n - 1)
            base = GREEN if f < 0.6 else AMBER if f < 0.85 else RED
            if i < active:
                col = base
            elif i == pk and pk > 0:
                col = mix(base, "#ffffff", 0.3)
            else:
                col = mix(PANEL, base, 0.12)
            self.itemconfigure(r, fill=col)
        self.after(40, self._tick)


class HealthRow(tk.Frame):
    def __init__(self, parent, title: str, fonts, bg=PANEL, on_click=None):
        super().__init__(parent, bg=bg, cursor="hand2" if on_click else "")
        self.dot = tk.Canvas(self, width=12, height=12, bg=bg, highlightthickness=0, bd=0)
        self.dot.pack(side="left", padx=(0, 8))
        self._d = self.dot.create_oval(2, 2, 10, 10, fill=OFF, outline="")
        self.title_lbl = tk.Label(self, text=title, bg=bg, fg=MUTED, font=fonts["sm"], width=9, anchor="w")
        self.title_lbl.pack(side="left")
        self.value = tk.Label(self, text="—", bg=bg, fg=TEXT, font=fonts["sm"], anchor="w",
                              cursor="hand2" if on_click else "")
        self.value.pack(side="left", fill="x", expand=True)
        if on_click:
            for w in (self, self.dot, self.title_lbl, self.value):
                w.bind("<Button-1>", lambda _e: on_click())

    def set(self, level: str, text: str):
        self.dot.itemconfigure(self._d, fill=HEALTH_COLOR.get(level, OFF))
        self.value.configure(text=text[:26] + ("…" if len(text) > 26 else ""),
                             fg=TEXT if level in ("ok", "warn") else (RED if level == "err" else MUTED))


class StatePill(tk.Canvas):
    def __init__(self, parent, font, bg=BG):
        super().__init__(parent, width=190, height=34, bg=bg, highlightthickness=0, bd=0)
        self.font = font
        self.set("IDLE", "")

    def set(self, state: str, sub: str):
        col, label = STATE_STYLE.get(state, STATE_STYLE["IDLE"])
        self.delete("all")
        self.create_polygon(rounded(1, 1, 189, 33, 16), smooth=True, fill=mix(BG, col, 0.14), outline=mix(BG, col, 0.6))
        self.create_oval(14, 12, 24, 22, fill=col, outline="")
        self.create_text(34, 17, text=state, fill=col, font=self.font, anchor="w")


# ═════════════════════════════════════════════════════════════════════════════
#  Диалоги
# ═════════════════════════════════════════════════════════════════════════════
class _Dialog(tk.Toplevel):
    def __init__(self, ui: "JarvisUI", title: str, size: str):
        super().__init__(ui.root)
        self.ui = ui
        self.title(title)
        self.configure(bg=BG)
        self.geometry(size)
        self.transient(ui.root)
        self.minsize(520, 380)


class SettingsDialog(_Dialog):
    def __init__(self, ui: "JarvisUI"):
        super().__init__(ui, "JARVIS — Настройки", "620x700")
        cfg, F = ui.cfg, ui.fonts
        from .stt import list_input_devices, unique_input_devices
        self.devs = unique_input_devices(list_input_devices())
        names = ["Авто (по умолчанию)"] + [d["name"] for d in self.devs]

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=18)
        body.columnconfigure(1, weight=1)
        self.vars: dict[str, tk.Variable] = {}
        r = [0]

        def header(text):
            tk.Label(body, text=text, bg=BG, fg=CYAN, font=F["sm_b"]).grid(row=r[0], column=0, columnspan=2,
                                                                           sticky="w", pady=(14, 4))
            r[0] += 1

        def row(label, widget):
            tk.Label(body, text=label, bg=BG, fg=MUTED, font=F["sm"]).grid(row=r[0], column=0, sticky="w",
                                                                           pady=5, padx=(0, 14))
            widget.grid(row=r[0], column=1, sticky="ew", pady=5)
            r[0] += 1

        def entry(key, value):
            v = tk.StringVar(value=str(value))
            self.vars[key] = v
            e = tk.Entry(body, textvariable=v, bg=PANEL2, fg=TEXT, insertbackground=TEXT, relief="flat",
                         font=F["body"], highlightthickness=1, highlightbackground=LINE, highlightcolor=CYAN)
            return e

        def combo(key, value, values):
            v = tk.StringVar(value=str(value))
            self.vars[key] = v
            return ttk.Combobox(body, textvariable=v, values=values, style="J.TCombobox", font=F["body"])

        def check(key, text, value):
            v = tk.BooleanVar(value=bool(value))
            self.vars[key] = v
            return tk.Checkbutton(body, text=text, variable=v, bg=BG, fg=TEXT, selectcolor=PANEL2,
                                  activebackground=BG, activeforeground=TEXT, font=F["sm"], bd=0,
                                  highlightthickness=0, anchor="w")

        stt, tts, oll = cfg["stt"], cfg["tts"], cfg["ollama"]
        header("ГОЛОС И МИКРОФОН")
        cur = stt.get("input_device")
        cur_name = "Авто (по умолчанию)" if cur in (None, "", "auto") else str(cur)
        row("Микрофон", combo("stt.input_device", cur_name, names))
        row("Слово-активатор", entry("stt.wake_word", stt.get("wake_word", "джарвис")))
        tk.Label(body, text="Одно слово, без знаков препинания — например «Марвин»", bg=BG, fg=MUTED,
                font=F["xs"]).grid(row=r[0], column=1, sticky="w", pady=(0, 4))
        r[0] += 1
        mp = tk.Frame(body, bg=BG)
        mp.columnconfigure(0, weight=1)
        v = tk.StringVar(value=str(stt.get("model_path", "")))
        self.vars["stt.model_path"] = v
        tk.Entry(mp, textvariable=v, bg=PANEL2, fg=TEXT, insertbackground=TEXT, relief="flat", font=F["body"],
                 highlightthickness=1, highlightbackground=LINE, highlightcolor=CYAN).grid(row=0, column=0, sticky="ew")
        RoundButton(mp, "Обзор", lambda: self._browse(v), 70, 30, bg=BG, font=F["sm"]).grid(row=0, column=1, padx=(8, 0))
        row("Модель Vosk", mp)
        row("Ждать команду, с", entry("stt.listen_timeout", stt.get("listen_timeout", 8)))
        row("Слушать продолжение, с", entry("stt.follow_up_sec", stt.get("follow_up_sec", 0)))
        row("", check("stt.beep", "Сигнал при активации", stt.get("beep", True)))
        row("", check("voice_mode", "Включать голосовой режим при запуске", cfg.get("voice_mode", False)))

        header("ОЗВУЧКА")
        row("", check("tts.enabled", "Озвучивать ответы", tts.get("enabled", True)))
        row("Режим", combo("tts.mode", tts.get("mode", "edge"), ["edge", "local", "auto"]))
        row("Голос (Edge)", combo("tts.ru_voice", tts.get("ru_voice", "ru-RU-DmitryNeural"),
                                  ["ru-RU-DmitryNeural", "ru-RU-SvetlanaNeural", "en-GB-RyanNeural",
                                   "en-US-GuyNeural"]))
        self.rate = tk.IntVar(value=int(tts.get("rate", 0)))
        sc = tk.Scale(body, from_=-50, to=50, orient="horizontal", variable=self.rate, bg=BG, fg=TEXT,
                      troughcolor=PANEL2, highlightthickness=0, bd=0, activebackground=CYAN, font=F["sm"])
        row("Скорость речи, %", sc)
        row("Локальный голос (SAPI)", entry("tts.local_voice", tts.get("local_voice", "")))
        row("", check("speak", "Озвучивать и текстовые команды", cfg.get("speak", True)))

        header("МОДЕЛЬ ИИ (OLLAMA)")
        self.model_combo = combo("ollama.model", oll.get("model", "gemma3:1b"), [oll.get("model", "gemma3:1b")])
        row("Модель", self.model_combo)
        threading.Thread(target=self._load_models, daemon=True).start()

        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=22, pady=(0, 18))
        RoundButton(bar, "Сохранить", self._save, 140, 40, bg=BG, fill=CYAN, fg="#03121a", outline=CYAN,
                    font=F["sm_b"]).pack(side="right")
        RoundButton(bar, "Отмена", self.destroy, 110, 40, bg=BG, font=F["sm"]).pack(side="right", padx=10)

    def _load_models(self):
        try:
            models = self.ui.h["ollama_models"]()
        except Exception:                                    # noqa: BLE001
            models = []
        if models:
            self.ui.post(lambda: self.model_combo.configure(values=models) if self.winfo_exists() else None)

    def _browse(self, var):
        d = filedialog.askdirectory(parent=self, title="Папка модели Vosk")
        if d:
            var.set(d)

    def _num(self, key, default):
        try:
            return float(str(self.vars[key].get()).replace(",", "."))
        except ValueError:
            return default

    @staticmethod
    def _sanitize_wake_word(raw: str) -> str:
        """Оставляет одно слово из букв — знаки препинания, лишние пробелы или вторая
        половина фразы (если случайно вписали «Эй, Джарвис!») раньше могли незаметно
        попадать в config.json и потом мешать распознаванию, потому что слово-
        активатор сравнивается с речью Vosk побуквенно."""
        words = re.findall(r"[a-zA-Zа-яА-ЯёЁ]+", raw or "")
        return words[0].lower() if words else "джарвис"

    def _save(self):
        dev = self.vars["stt.input_device"].get()
        changes = {
            "stt.input_device": None if dev.startswith("Авто") else dev,
            "stt.wake_word": self._sanitize_wake_word(self.vars["stt.wake_word"].get()),
            "stt.model_path": self.vars["stt.model_path"].get().strip(),
            "stt.listen_timeout": max(2.0, self._num("stt.listen_timeout", 8.0)),
            "stt.follow_up_sec": max(0.0, self._num("stt.follow_up_sec", 0.0)),
            "stt.beep": bool(self.vars["stt.beep"].get()),
            "voice_mode": bool(self.vars["voice_mode"].get()),
            "tts.enabled": bool(self.vars["tts.enabled"].get()),
            "tts.mode": self.vars["tts.mode"].get(),
            "tts.ru_voice": self.vars["tts.ru_voice"].get(),
            "tts.rate": int(self.rate.get()),
            "tts.local_voice": self.vars["tts.local_voice"].get().strip(),
            "speak": bool(self.vars["speak"].get()),
            "ollama.model": self.vars["ollama.model"].get().strip() or "gemma3:1b",
        }
        self.ui.h["settings_saved"](changes)
        self.destroy()


class DiagDialog(_Dialog):
    TAGS = {"step": (CYAN, True), "ok": (GREEN, False), "warn": (AMBER, False), "err": (RED, False),
            "info": (MUTED, False)}

    def __init__(self, ui: "JarvisUI"):
        super().__init__(ui, "JARVIS — Диагностика голоса", "820x620")
        F = ui.fonts
        tk.Label(self, text="Проверка тракта: микрофон → устройство → PCM → Vosk → текст", bg=BG, fg=TEXT,
                 font=F["h2"]).pack(anchor="w", padx=22, pady=(18, 2))
        tk.Label(self, text="Нажмите «Запустить» и скажите: «Джарвис, открой калькулятор».", bg=BG, fg=MUTED,
                 font=F["sm"]).pack(anchor="w", padx=22)
        self.level = LevelBar(self, width=776, height=12, bg=BG, segments=48)
        self.level.pack(padx=22, pady=12, anchor="w")
        frame = tk.Frame(self, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        frame.pack(fill="both", expand=True, padx=22)
        self.text = tk.Text(frame, bg=PANEL, fg=TEXT, relief="flat", bd=0, wrap="word", font=F["mono"], padx=14,
                            pady=12, spacing3=3, state="disabled")
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.text.yview, style="J.Vertical.TScrollbar")
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(fill="both", expand=True)
        for tag, (col, bold) in self.TAGS.items():
            self.text.tag_configure(tag, foreground=col, font=F["mono_b"] if bold else F["mono"],
                                    spacing1=8 if bold else 0)
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=22, pady=14)
        self.run_btn = RoundButton(bar, "Запустить (7 с)", self._run, 170, 40, bg=BG, fill=CYAN, fg="#03121a",
                                   outline=CYAN, font=F["sm_b"])
        self.run_btn.pack(side="left")
        RoundButton(bar, "Копировать отчёт", self._copy, 160, 40, bg=BG, font=F["sm"]).pack(side="left", padx=10)
        RoundButton(bar, "Закрыть", self.destroy, 100, 40, bg=BG, font=F["sm"]).pack(side="right")
        self.stop_evt = threading.Event()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def log(self, kind: str, msg: str):
        def _do():
            if not self.winfo_exists():
                return
            self.text.configure(state="normal")
            prefix = {"ok": "✔ ", "warn": "⚠ ", "err": "✖ ", "info": "  ", "step": ""}.get(kind, "")
            self.text.insert("end", prefix + msg + "\n", kind)
            self.text.see("end")
            self.text.configure(state="disabled")
        self.ui.post(_do)

    def _run(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self.run_btn.set_enabled(False)
        self.stop_evt.clear()
        self.ui.h["diagnostics"](self.log, self.level.set, self.stop_evt,
                                 lambda ok: self.ui.post(lambda: self.run_btn.set_enabled(True)
                                                         if self.winfo_exists() else None))

    def _copy(self):
        self.clipboard_clear()
        self.clipboard_append(self.text.get("1.0", "end"))

    def _close(self):
        self.stop_evt.set()
        self.destroy()


# ═════════════════════════════════════════════════════════════════════════════
#  Главное окно
# ═════════════════════════════════════════════════════════════════════════════
class JarvisUI:
    def __init__(self, root: tk.Tk, cfg, handlers: dict):
        self.root, self.cfg, self.h = root, cfg, handlers
        self._q: queue.Queue = queue.Queue()
        self.state = "IDLE"
        self.voice_on = False
        self._history: list[str] = []
        self._hist_i = 0
        self._err_job = None
        self._speaking = False
        self._init_fonts_and_styles()
        self._build()
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.bind("<Escape>", lambda _e: self.h["stop_speaking"]())
        root.bind("<Control-m>", lambda _e: self._toggle_voice_key())
        self._pump()

    # ── потокобезопасная очередь ─────────────────────────────────────────────
    def post(self, fn, *a, **kw):
        self._q.put((fn, a, kw))

    def _pump(self):
        try:
            for _ in range(80):
                fn, a, kw = self._q.get_nowait()
                try:
                    fn(*a, **kw)
                except tk.TclError:
                    pass
                except Exception:                            # noqa: BLE001
                    import logging
                    logging.getLogger("jarvis.ui").exception("ui task")
        except queue.Empty:
            pass
        self.root.after(25, self._pump)

    # ── шрифты и ttk-стили ───────────────────────────────────────────────────
    def _init_fonts_and_styles(self):
        r = self.root
        head = pick_font(r, ["Bahnschrift", "Segoe UI Variable Display", "Segoe UI"])
        body = pick_font(r, ["Segoe UI Variable Text", "Segoe UI", "Calibri"])
        mono = pick_font(r, ["Cascadia Mono", "Consolas", "Courier New"], "Courier")
        self.fonts = {
            "logo": (head, 20, "bold"), "h1": (head, 20, "bold"), "h2": (head, 13, "bold"),
            "state": (head, 15, "bold"), "pill": (head, 10, "bold"),
            "body": (body, 11), "body_b": (body, 11, "bold"), "sm": (body, 9), "sm_b": (body, 9, "bold"),
            "xs": (body, 8), "mono": (mono, 10), "mono_b": (mono, 10, "bold"), "big": (body, 11, "bold"),
        }
        self.body_family = body
        st = ttk.Style(r)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("J.Vertical.TScrollbar", background=LINE, troughcolor=PANEL, bordercolor=PANEL,
                     arrowcolor=MUTED, gripcount=0, relief="flat", width=10)
        st.map("J.Vertical.TScrollbar", background=[("active", MUTED)])
        st.configure("J.TCombobox", fieldbackground=PANEL2, background=PANEL2, foreground=TEXT,
                     arrowcolor=CYAN, bordercolor=LINE, lightcolor=PANEL2, darkcolor=PANEL2, insertcolor=TEXT,
                     padding=5)
        st.map("J.TCombobox", fieldbackground=[("readonly", PANEL2)], foreground=[("readonly", TEXT)],
               selectbackground=[("readonly", PANEL2)], selectforeground=[("readonly", TEXT)])
        r.option_add("*TCombobox*Listbox.background", PANEL2)
        r.option_add("*TCombobox*Listbox.foreground", TEXT)
        r.option_add("*TCombobox*Listbox.selectBackground", BLUE)
        r.option_add("*TCombobox*Listbox.font", (body, 10))

    # ── построение окна ──────────────────────────────────────────────────────
    def _build(self):
        r, F = self.root, self.fonts
        r.title("JARVIS")
        r.geometry(str(self.cfg.data.get("ui", {}).get("geometry", "1180x780")))
        r.minsize(1000, 680)
        r.configure(bg=BG)

        outer = tk.Frame(r, bg=BG)
        outer.pack(fill="both", expand=True, padx=16, pady=16)

        # ─ боковая панель ─
        side = tk.Frame(outer, bg=PANEL, width=304, highlightbackground=LINE, highlightthickness=1)
        side.pack(side="left", fill="y", padx=(0, 14))
        side.pack_propagate(False)
        tk.Label(side, text="J . A . R . V . I . S", bg=PANEL, fg=TEXT, font=F["logo"]).pack(pady=(24, 0))
        tk.Label(side, text="LOCAL AI  •  WINDOWS", bg=PANEL, fg=CYAN, font=F["xs"]).pack(pady=(2, 6))
        self.orb = Orb(side, PANEL, on_click=lambda: self.h["mic"]())
        self.orb.pack(pady=(4, 0))
        self.state_label = tk.Label(side, text="ОЖИДАНИЕ", bg=PANEL, fg=BLUE, font=F["state"])
        self.state_label.pack()
        self.sub_label = tk.Label(side, text="голос выключен", bg=PANEL, fg=MUTED, font=F["sm"])
        self.sub_label.pack(pady=(0, 10))

        lv = tk.Frame(side, bg=PANEL)
        lv.pack(fill="x", padx=26)
        tk.Label(lv, text="Уровень микрофона", bg=PANEL, fg=MUTED, font=F["xs"]).pack(anchor="w")
        self.level = LevelBar(lv, width=250, height=10, bg=PANEL)
        self.level.pack(anchor="w", pady=(3, 0))

        vm = tk.Frame(side, bg=PANEL)
        vm.pack(fill="x", padx=26, pady=(16, 6))
        tk.Label(vm, text="Voice Mode", bg=PANEL, fg=TEXT, font=F["body_b"]).pack(side="left")
        self.switch = Switch(vm, lambda v: self.h["toggle_voice"](v), bg=PANEL)
        self.switch.pack(side="right")
        tk.Label(side, text="«Джарвис» → команда → ответ → ожидание", bg=PANEL, fg=MUTED, font=F["xs"]).pack(
            anchor="w", padx=26)

        tk.Frame(side, bg=LINE, height=1).pack(fill="x", padx=26, pady=14)
        self.health = {}
        hp = tk.Frame(side, bg=PANEL)
        hp.pack(fill="x", padx=26)
        for key, title in (("mic", "Микрофон"), ("vosk", "Vosk"), ("ollama", "Ollama"), ("model", "Модель"),
                           ("tts", "Озвучка")):
            row = HealthRow(hp, title, F, on_click=self._open_model_picker if key == "model" else None)
            row.pack(fill="x", pady=3)
            self.health[key] = row
        tk.Label(hp, text="нажмите «Модель», чтобы переключить", bg=PANEL, fg=OFF, font=F["xs"]).pack(
            anchor="w", pady=(2, 0))
        self.health["model"].set("off", str(self.cfg["ollama"].get("model", "gemma3:1b")))

        # Кнопки скрываются, когда доступен трей — тогда «Диагностика»/«Настройки» открываются
        # через правый клик по значку рядом с часами, и в главном окне остаётся только самое
        # нужное. Если трея нет (не установлен pystray), main.py покажет эти кнопки обратно —
        # иначе до диагностики и настроек было бы не добраться.
        self._btns_frame = tk.Frame(side, bg=PANEL)
        RoundButton(self._btns_frame, "Диагностика", self._open_diag, 118, 38, bg=PANEL,
                   font=F["sm_b"]).pack(side="left")
        RoundButton(self._btns_frame, "Настройки", self._open_settings, 118, 38, bg=PANEL,
                   font=F["sm_b"]).pack(side="right")
        self._btns_frame.pack(side="bottom", fill="x", padx=22, pady=20)

        # ─ основная область ─
        main = tk.Frame(outer, bg=BG)
        main.pack(side="left", fill="both", expand=True)
        head = tk.Frame(main, bg=BG)
        head.pack(fill="x", pady=(2, 12))
        tk.Label(head, text="Диалог", bg=BG, fg=TEXT, font=F["h1"]).pack(side="left")
        self.pill = StatePill(head, F["pill"])
        self.pill.pack(side="right")

        chat_frame = tk.Frame(main, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        chat_frame.pack(fill="both", expand=True)
        self.chat = tk.Text(chat_frame, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat", bd=0, wrap="word",
                            padx=26, pady=20, font=F["body"], spacing1=0, spacing3=2, cursor="arrow",
                            selectbackground=BLUE)
        sb = ttk.Scrollbar(chat_frame, orient="vertical", command=self.chat.yview, style="J.Vertical.TScrollbar")
        self.chat.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.chat.pack(fill="both", expand=True)
        t = self.chat
        t.tag_configure("ts", foreground=OFF, font=F["mono"])
        t.tag_configure("who_you", foreground=VIOLET, font=F["sm_b"])
        t.tag_configure("who_jarvis", foreground=CYAN, font=F["sm_b"])
        t.tag_configure("who_sys", foreground=MUTED, font=F["sm_b"])
        t.tag_configure("who_err", foreground=RED, font=F["sm_b"])
        t.tag_configure("via", foreground=MUTED, font=F["xs"])
        for kind, col in (("you", TEXT), ("jarvis", TEXT), ("system", MUTED), ("error", "#ffb3c0")):
            t.tag_configure("body_" + kind, foreground=col, lmargin1=16, lmargin2=16, spacing3=12,
                            spacing1=3, font=F["body"])
        t.tag_configure("lines", foreground=MUTED, lmargin1=16, lmargin2=16, font=F["mono"], spacing3=2)
        t.configure(state="disabled")

        self.live = tk.Label(main, text="", bg=BG, fg=MUTED, font=F["mono"], anchor="w")
        self.live.pack(fill="x", pady=(8, 0))

        bottom = tk.Frame(main, bg=BG)
        bottom.pack(fill="x", pady=(6, 0))
        wrap = tk.Frame(bottom, bg=PANEL2, highlightbackground=LINE, highlightcolor=CYAN, highlightthickness=1)
        wrap.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.entry = tk.Entry(wrap, bg=PANEL2, fg=TEXT, insertbackground=CYAN, relief="flat", bd=0, font=F["body"])
        self.entry.pack(fill="x", expand=True, ipady=13, padx=14)
        self.entry.bind("<Return>", lambda _e: self._send())
        self.entry.bind("<Up>", lambda _e: self._history_nav(-1))
        self.entry.bind("<Down>", lambda _e: self._history_nav(1))
        self.entry.bind("<FocusIn>", lambda _e: wrap.configure(highlightbackground=CYAN))
        self.entry.bind("<FocusOut>", lambda _e: wrap.configure(highlightbackground=LINE))
        self.mic_btn = RoundButton(bottom, "", lambda: self.h["mic"](), 52, 48, bg=BG, fill=PANEL2, icon="mic",
                                   outline=LINE, radius=14)
        self.mic_btn.pack(side="left", padx=(0, 8))
        RoundButton(bottom, "Отправить", self._send, 138, 48, bg=BG, fill=CYAN, fg="#03121a", outline=CYAN,
                    font=F["sm_b"], radius=14, icon="send", icon_size=14).pack(side="left")

        self.errbar = tk.Label(main, text="", bg=BG, fg=RED, font=F["sm"], anchor="w", justify="left", wraplength=760)
        self.errbar.pack(fill="x", pady=(8, 0))
        self.entry.focus_set()
        self.add_message("JARVIS", "Система запущена. Пишите команды или включите Voice Mode и скажите «Джарвис».",
                         "jarvis")

    # ── публичный (потокобезопасный) API ─────────────────────────────────────
    def set_state(self, state: str, sub: str = ""):
        self.post(self._set_state, state, sub)

    def add_message(self, who: str, text: str, kind: str = "jarvis", voice: bool = False, lines=None):
        self.post(self._add_message, who, text, kind, voice, lines or [])

    def set_partial(self, text: str):
        self.post(lambda: self.live.configure(text=("▸ слышу:  " + text) if text else ""))

    def set_heard(self, text: str, accepted: bool):
        if not accepted:
            self.post(lambda: self.live.configure(text=f"▸ без «Джарвис»:  {text}"))

    def set_level(self, x: float):
        self.post(self._set_level, x)

    def set_health(self, key: str, level: str, text: str):
        self.post(lambda: self.health[key].set(level, text) if key in self.health else None)

    def set_voice_mode(self, on: bool):
        self.post(self._set_voice_mode, on)

    def set_quick_buttons_visible(self, visible: bool):
        self.post(self._set_quick_buttons_visible, visible)

    def show_error(self, text: str):
        self.post(self._show_error, text)

    # ── реализация (главный поток) ───────────────────────────────────────────
    def _set_level(self, x):
        self.level.set(x)
        self.orb.set_level(x)

    def _set_voice_mode(self, on):
        self.voice_on = on
        self.switch.set(on)

    def _set_quick_buttons_visible(self, visible):
        mapped = self._btns_frame.winfo_ismapped()
        if visible and not mapped:
            self._btns_frame.pack(side="bottom", fill="x", padx=22, pady=20)
        elif not visible and mapped:
            self._btns_frame.pack_forget()

    def _set_state(self, state, sub):
        self.state = state
        col, label = STATE_STYLE.get(state, STATE_STYLE["IDLE"])
        self.orb.set_state(state)
        self.state_label.configure(text=label, fg=col)
        self.sub_label.configure(text=sub)
        self.pill.set(state, sub)
        self._speaking = state == "SPEAKING"
        if state == "SPEAKING":
            self.mic_btn.configure_style(fill=mix(PANEL2, RED, 0.35), icon="stop", fg=TEXT, outline=RED)
        elif state == "LISTENING":
            self.mic_btn.configure_style(fill=GREEN, icon="mic", fg="#03150e", outline=GREEN)
        else:
            self.mic_btn.configure_style(fill=PANEL2, icon="mic", fg=TEXT, outline=LINE)
        if state != "LISTENING":
            self.live.configure(text="" if state != "THINKING" else "▸ Jarvis думает…")

    def _add_message(self, who, text, kind, voice, lines):
        t = self.chat
        t.configure(state="normal")
        who_tag = {"you": "who_you", "jarvis": "who_jarvis", "system": "who_sys", "error": "who_err"}.get(kind, "who_jarvis")
        t.insert("end", time.strftime("%H:%M:%S") + "   ", "ts")
        t.insert("end", who, who_tag)
        if voice:
            t.insert("end", "   · голос", "via")
        t.insert("end", "\n")
        t.insert("end", (text or "…") + "\n", "body_" + kind)
        for ln in lines:
            t.insert("end", "  " + ln + "\n", "lines")
        if lines:
            t.insert("end", "\n")
        if int(t.index("end-1c").split(".")[0]) > 2500:
            t.delete("1.0", "400.0")
        t.see("end")
        t.configure(state="disabled")

    def _show_error(self, text):
        self.errbar.configure(text="⚠  " + text)
        self._add_message("СИСТЕМА", text, "error", False, [])
        if self._err_job:
            self.root.after_cancel(self._err_job)
        self._err_job = self.root.after(20000, lambda: self.errbar.configure(text=""))

    # ── действия пользователя ────────────────────────────────────────────────
    def _send(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        self._history.append(text)
        self._hist_i = len(self._history)
        self.h["send"](text)

    def _history_nav(self, d):
        if not self._history:
            return "break"
        self._hist_i = max(0, min(len(self._history), self._hist_i + d))
        self.entry.delete(0, "end")
        if self._hist_i < len(self._history):
            self.entry.insert(0, self._history[self._hist_i])
        return "break"

    def _toggle_voice_key(self):
        self.switch._toggle()

    def _open_model_picker(self):
        """Всплывающий список моделей Ollama — клик по строке сразу переключает модель."""
        if getattr(self, "_model_popup", None) is not None and self._model_popup.winfo_exists():
            self._model_popup.lift()
            return
        win = tk.Toplevel(self.root)
        win.transient(self.root)
        win.title("Модель Ollama")
        win.configure(bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        x = max(0, self.root.winfo_pointerx() - 40)
        y = max(0, self.root.winfo_pointery() - 20)
        win.geometry(f"270x380+{x}+{y}")
        win.resizable(False, False)
        win.attributes("-topmost", True)
        self._model_popup = win
        F = self.fonts
        tk.Label(win, text="Модель Ollama", bg=PANEL, fg=CYAN, font=F["sm_b"]).pack(anchor="w", padx=14,
                                                                                    pady=(12, 4))
        body = tk.Frame(win, bg=PANEL)
        body.pack(fill="both", expand=True, padx=8, pady=4)
        status = tk.Label(body, text="Загрузка списка…", bg=PANEL, fg=MUTED, font=F["sm"])
        status.pack(anchor="w", padx=6, pady=8)

        def fill(models):
            if not win.winfo_exists():
                return
            status.destroy()
            cur = str(self.cfg["ollama"].get("model", ""))
            if not models:
                tk.Label(body, text="Моделей не найдено.\nВыполните в терминале:\nollama pull <модель>",
                         bg=PANEL, fg=MUTED, font=F["sm"], justify="left").pack(anchor="w", padx=6)
                return
            for m in models:
                is_cur = m == cur or m == cur + ":latest"
                row = tk.Label(body, text=("●  " if is_cur else "    ") + m, bg=PANEL,
                               fg=(CYAN if is_cur else TEXT), font=F["sm_b"] if is_cur else F["sm"],
                               anchor="w", cursor="hand2")
                row.pack(fill="x", padx=6, pady=3)
                row.bind("<Enter>", lambda _e, w=row: w.configure(bg=PANEL2))
                row.bind("<Leave>", lambda _e, w=row: w.configure(bg=PANEL))
                row.bind("<Button-1>", lambda _e, name=m: self._pick_model(name, win))

        def load():
            try:
                models = self.h["ollama_models"]()
            except Exception:                                # noqa: BLE001
                models = []
            self.post(fill, models)
        threading.Thread(target=load, daemon=True).start()
        RoundButton(win, "Закрыть", win.destroy, 100, 34, bg=PANEL, font=F["sm"]).pack(pady=(4, 10))

    def _pick_model(self, name: str, win: tk.Toplevel):
        if win.winfo_exists():
            win.destroy()
        self.h["switch_model"](name)

    def _open_settings(self):
        SettingsDialog(self)

    def _open_diag(self):
        DiagDialog(self)

    def _close(self):
        try:
            self.cfg.data.setdefault("ui", {})["geometry"] = self.root.geometry().split("+")[0]
            self.h["close"]()
        finally:
            self.root.destroy()
