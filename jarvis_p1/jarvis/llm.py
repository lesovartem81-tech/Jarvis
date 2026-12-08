"""Клиент локальной модели Ollama (HTTP API на localhost:11434) без внешних зависимостей.

Ollama работает офлайн: интернет нужен только чтобы один раз скачать модель.
Модель получает список инструментов и возвращает JSON с действиями.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from typing import Optional

from . import tools

log = logging.getLogger("jarvis.llm")


class LLMError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind          # offline | no_model | timeout | bad


SYSTEM_PROMPT = """Ты — планировщик действий Джарвиса, ассистента для управления Windows 11.
Тебя вызывают ТОЛЬКО когда пользователь похож на команду для компьютера — не для светской беседы.
Отвечай СТРОГО одним JSON-объектом и ничем больше — без пояснений, без markdown, без текста до или
после JSON:
{{"say": "короткий ответ", "actions": [{{"tool": "имя", "args": {{...}}}}]}}

Схема:
- "say": string, ОБЯЗАТЕЛЬНОЕ поле, НИКОГДА не пустая строка. По-русски, коротко (до 12 слов),
  без эмодзи и без списков. Если действие выполнено — короткое подтверждение («Готово.», «Убавил.»).
  Если просьба неясна — короткий уточняющий вопрос.
- "actions": array, может быть пустым []. Только инструменты из списка ниже, с их параметрами.
  Числа — целые.
- Ничего не выдумывай: если нужного инструмента нет в списке — скажи об этом в "say" и оставь
  "actions" пустым, не выбирай ближайший по смыслу чужой инструмент.

Инструменты:
{tools}

Примеры:
Пользователь: сделай звук потише
{{"say": "Убавил.", "actions": [{{"tool": "change_volume", "args": {{"delta": -15}}}}]}}
Пользователь: открой телеграм и поставь громкость на половину
{{"say": "Готово.", "actions": [{{"tool": "open_target", "args": {{"query": "Telegram"}}}}, {{"tool": "set_volume", "args": {{"percent": 50}}}}]}}
Пользователь: сделай мне кофе
{{"say": "Такого я не умею.", "actions": []}}
Пользователь: поставь таймер на пять минут для чая
{{"say": "Таймер на пять минут.", "actions": [{{"tool": "set_timer", "args": {{"seconds": 300, "label": "Чай"}}}}]}}
"""

CHAT_SYSTEM_PROMPT = """Ты — Джарвис, голосовой ассистент на компьютере пользователя. Тебя вызывают,
когда пользователь просто разговаривает или спрашивает что-то (не даёт команду компьютеру).

Отвечай по-русски, живо и по-человечески, 1–2 короткими предложениями. Никакого JSON, markdown,
списков и эмодзи — только обычный текст ответа, и ничего больше.

Если из вопроса ясно, что нужно реальное действие на компьютере (открыть программу, что-то
настроить и т. п.) — не выдумывай, что сделал это; скажи, что не понял команду, и попроси
переформулировать."""


class OllamaClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._model: Optional[str] = None

    # ── HTTP ─────────────────────────────────────────────────────────────────
    def _request(self, path: str, payload: Optional[dict] = None, timeout: float = 5.0):
        url = self.cfg["host"].rstrip("/") + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")[:300]
            if e.code == 404:
                raise LLMError("no_model", body) from e
            raise LLMError("bad", f"HTTP {e.code}: {body}") from e
        except (urllib.error.URLError, ConnectionError, OSError) as e:
            if "timed out" in str(e).lower():
                raise LLMError("timeout", "Модель отвечает слишком долго.") from e
            raise LLMError("offline", "Ollama не запущена.") from e

    def models(self) -> list[str]:
        data = self._request("/api/tags", timeout=2.0)
        return [m["name"] for m in data.get("models", [])]

    def available(self) -> bool:
        try:
            self.models()
            return True
        except LLMError:
            return False

    def model(self) -> str:
        configured = str(self.cfg.get("model") or "").strip()
        # Не используем cloud-модели в бесплатной локальной сборке.
        if configured and ":cloud" not in configured.lower():
            return configured
        if self._model:
            return self._model
        names = self.models()
        if not names:
            raise LLMError("no_model", "В Ollama нет ни одной локальной модели. Выполните: ollama pull gemma3:1b")
        local_names = [n for n in names if ":cloud" not in n.lower()]
        preferred = ["gemma3:1b", "gemma4:26b", "qwen2:0.5b"]
        for wanted in preferred:
            if wanted in local_names:
                self._model = wanted
                break
        else:
            if not local_names:
                raise LLMError("no_model", "Найдены только cloud-модели. Установите локальную модель Ollama, например gemma3:1b.")
            self._model = local_names[0]
        log.info("Выбрана локальная модель Ollama: %s", self._model)
        return self._model

    def warmup(self) -> None:
        """Заранее загружает модель в память Ollama, чтобы первый ответ не был медленным."""
        try:
            self._request("/api/generate", {"model": self.model(), "prompt": "", "stream": False,
                                            "keep_alive": self.cfg.get("keep_alive", "30m")}, timeout=120.0)
        except LLMError as e:
            log.info("warmup: %s", e)

    # ── планирование (tool-planning mode) ────────────────────────────────────
    def plan(self, text: str, history: list[tuple[str, str]]) -> dict:
        messages = [{"role": "system", "content": SYSTEM_PROMPT.format(tools=tools.describe_tools())}]
        for u, a in history[-6:]:
            messages.append({"role": "user", "content": u})
            messages.append({"role": "assistant", "content": json.dumps({"say": a, "actions": []},
                                                                        ensure_ascii=False)})
        messages.append({"role": "user", "content": text})
        payload = {
            "model": self.model(), "messages": messages, "stream": False, "format": "json",
            "keep_alive": self.cfg.get("keep_alive", "30m"),
            "options": {"temperature": 0.1, "num_ctx": 4096},
        }
        data = self._request("/api/chat", payload, timeout=float(self.cfg.get("timeout", 90)))
        content = (data.get("message") or {}).get("content", "")
        return parse_plan(content)

    # ── обычный разговор (conversational mode) ───────────────────────────────
    def chat(self, text: str, history: list[tuple[str, str]]) -> str:
        """Простой текстовый ответ без JSON — для вопросов и болтовни, а не команд.

        Отдельный, более простой промпт без списка инструментов сильно надёжнее для маленьких
        локальных моделей (1–3B): им не нужно одновременно решать «нужно ли действие» и держать
        в голове десятки инструментов, только чтобы сказать «привет» в ответ на «привет»."""
        messages = [{"role": "system", "content": CHAT_SYSTEM_PROMPT}]
        for u, a in history[-6:]:
            messages.append({"role": "user", "content": u})
            messages.append({"role": "assistant", "content": a})
        messages.append({"role": "user", "content": text})
        payload = {
            "model": self.model(), "messages": messages, "stream": False,
            "keep_alive": self.cfg.get("keep_alive", "30m"),
            "options": {"temperature": 0.5, "num_ctx": 2048, "num_predict": 120},
        }
        data = self._request("/api/chat", payload, timeout=float(self.cfg.get("timeout", 90)))
        content = (data.get("message") or {}).get("content", "").strip()
        content = re.sub(r"[`*_#]+", "", content)             # маленькие модели иногда добавляют markdown
        return content or "Не понял вопрос — переформулируйте, пожалуйста."


def parse_plan(content: str) -> dict:
    """Достаёт JSON-план из ответа модели; если это не JSON — считаем ответ обычным текстом."""
    content = content.strip()
    obj = None
    try:
        obj = json.loads(content)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", content, re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
            except json.JSONDecodeError:
                obj = None
    if not isinstance(obj, dict):
        return {"say": content[:300], "actions": []}
    say = obj.get("say")
    actions = obj.get("actions")
    if not isinstance(actions, list):
        actions = []
    clean = []
    for a in actions:
        if isinstance(a, dict) and isinstance(a.get("tool"), str):
            args = a.get("args")
            clean.append({"tool": a["tool"], "args": args if isinstance(args, dict) else {}})
    return {"say": say if isinstance(say, str) else "", "actions": clean}
