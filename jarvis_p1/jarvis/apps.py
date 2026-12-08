"""Индекс приложений из меню «Пуск» (включая приложения из Microsoft Store)."""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Optional

from . import winapi
from .config import data_dir
from .nlp import best_match, score

log = logging.getLogger("jarvis.apps")

CACHE_TTL = 24 * 3600


class AppIndex:
    def __init__(self):
        self.apps: dict[str, str] = {}              # имя → AppID
        self.cache = data_dir() / "apps.json"
        self._lock = threading.Lock()
        self._load_cache()

    # ── кэш ──────────────────────────────────────────────────────────────────
    def _load_cache(self):
        try:
            d = json.loads(self.cache.read_text(encoding="utf-8"))
            self.apps = d.get("apps", {})
            self._stamp = d.get("time", 0)
        except Exception:
            self._stamp = 0

    def refresh_async(self, force=False):
        if not winapi.IS_WIN:
            return
        if not force and self.apps and time.time() - self._stamp < CACHE_TTL:
            return
        threading.Thread(target=self.refresh, daemon=True).start()

    def refresh(self):
        try:
            out = winapi.powershell("Get-StartApps | ConvertTo-Json -Compress", timeout=40)
            data = json.loads(out) if out else []
            if isinstance(data, dict):
                data = [data]
            apps = {a["Name"]: a["AppID"] for a in data if a.get("Name") and a.get("AppID")}
            with self._lock:
                self.apps = apps
            self.cache.write_text(json.dumps({"time": time.time(), "apps": apps}, ensure_ascii=False),
                                  encoding="utf-8")
            log.info("Индекс приложений: %d", len(apps))
        except Exception as e:                       # noqa: BLE001
            log.warning("Не удалось обновить индекс приложений: %s", e)

    # ── поиск и запуск ───────────────────────────────────────────────────────
    def find(self, query: str) -> tuple[Optional[str], float]:
        with self._lock:
            names = list(self.apps)
        # «Word» найдёт «Microsoft Word»; «код» → «Visual Studio Code» и т. д.
        name, s = best_match(query, names)
        return name, s

    def find_many(self, queries: list[str]) -> tuple[Optional[str], float]:
        best, best_s = None, 0.0
        for q in queries:
            n, s = self.find(q)
            if n and s > best_s:
                best, best_s = n, s
        return best, best_s

    def launch(self, name: str):
        app_id = self.apps[name]
        winapi.start_detached(["explorer.exe", f"shell:AppsFolder\\{app_id}"])

    def score(self, query: str, name: str) -> float:
        return score(query, name)
