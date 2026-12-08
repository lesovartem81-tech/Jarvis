"""Настройки: %APPDATA%\\Jarvis\\config.json (создаётся при первом запуске)."""
from __future__ import annotations

import copy
import json
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger("jarvis.config")


def data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home()))) / "Jarvis"
    else:
        base = Path.home() / ".config" / "jarvis"
    base.mkdir(parents=True, exist_ok=True)
    return base


CONFIG_VERSION = 6

DEFAULTS = {
    "config_version": CONFIG_VERSION,
    "language": "ru",                   # язык интерфейса и голоса (ru / en)
    "hotkey": "win+j",                  # глобальная горячая клавиша (работает из любого окна Windows)
    "speak": True,                      # озвучивать ответы на текстовые команды
    "voice_mode": False,                # включать голосовой режим при запуске
    "wake_word": False,                 # (устар.) см. stt.wake_word
    "auto_hide_sec": 7,
    "hide_on_blur": True,
    "ollama": {
        "enabled": True,
        "host": "http://127.0.0.1:11434",
        "model": "gemma3:1b",
        "timeout": 90,
        "keep_alive": "30m",
    },
    "stt": {
        "enabled": True,
        "wake_word": "джарвис",
        # варианты, которыми Vosk может записать слово-активатор
        "wake_aliases": ["жарвис", "джарвиз", "джервис", "гарвис", "ярвис", "чарвис", "джарви"],
        "model_path": "%APPDATA%\\Jarvis\\vosk-model-small-ru-0.22",
        "input_device": None,           # None = микрофон по умолчанию; или имя («Realtek», «USB»)
        "block_ms": 100,                # размер аудио-блока
        "listen_timeout": 8.0,          # сколько ждать команду после «Джарвис»
        "confirm_timeout": 8.0,         # сколько ждать «да/нет» после вопроса
        "follow_up_sec": 0.0,           # >0: после ответа слушать продолжение без «Джарвис»
        "tail_sec": 0.7,                # пауза после речи Jarvis, пока микрофон ещё глушится
        "beep": False,                  # короткий сигнал при активации (может попасть в микрофон)
    },
    "tts": {
        "enabled": True,
        "mode": "edge",                 # edge (нужен интернет) / local (Windows SAPI) / auto
        "rate": 0,                      # % к нормальной скорости для edge (-50…+50)
        "local_rate": 175,              # слов в минуту для local
        "volume": 1.0,
        "pitch": "-2Hz",
        "ru_voice": "ru-RU-DmitryNeural",
        "en_voice": "en-GB-RyanNeural",
        "local_voice": "",              # часть имени SAPI-голоса, например «Irina» или «Pavel»
    },
    # свои сокращения: "мой браузер": "chrome", "рабочая папка": "D:\\Work"
    "aliases": {},
}


def _merge(base: dict, extra: dict) -> dict:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


class Config:
    def __init__(self):
        self.path = data_dir() / "config.json"
        self.data = copy.deepcopy(DEFAULTS)
        self._old_version = 0
        self._load_failed = False
        self.load()
        self._migrate()
        # Если модель не задана, используем локальную Gemma 3 1B.
        # Она не требует платного cloud-доступа.
        current_model = str(self.data.get("ollama", {}).get("model") or "")
        # Cloud-модели не используем: пользователь хочет полностью бесплатный
        # локальный режим. Если старая конфигурация содержала :cloud,
        # автоматически возвращаемся на уже установленную Gemma 3 1B.
        if not current_model or current_model.endswith(":cloud"):
            self.data["ollama"]["model"] = "gemma3:1b"
            self.save()

    def _migrate(self):
        """Старые конфиги (v5): убираем устаревшие ключи и дописываем новые.

        Если файл не прочитался (битый JSON) — self._load_failed уже True и load()
        сам сохранил безопасную резервную копию сломанного файла; здесь просто
        переносим версию, ничего заново не перезаписываем сверх того, что уже сделал load()."""
        if self._load_failed:
            return
        if self._old_version < CONFIG_VERSION:
            stt = self.data.get("stt", {})
            for k in ("chunk", "silence_threshold", "sample_rate", "silence_sec", "session_timeout"):
                stt.pop(k, None)
            self.data["config_version"] = CONFIG_VERSION
            self.save()

    def load(self):
        if not self.path.exists():
            self.save()
            return
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as e:
            log.warning("Не удалось прочитать config.json: %s — использую значения по умолчанию", e)
            self._load_failed = True
            return
        try:
            loaded = json.loads(raw)
        except ValueError as e:
            # Файл повреждён (антивирус помешал записи, программа закрылась во время
            # сохранения, две копии Jarvis писали одновременно…). Раньше эта ошибка
            # тихо проглатывалась, а следующая же миграция тут же переписывала файл
            # значениями по умолчанию — то есть все настройки (включая слово-
            # активатор) молча слетали на «джарвис» без единого предупреждения.
            # Теперь: сохраняем повреждённый файл рядом для восстановления и честно
            # предупреждаем в логе, вместо того чтобы просто стереть его дефолтами.
            log.warning("config.json повреждён (%s) — переименовываю в .broken и начинаю "
                       "с настроек по умолчанию", e)
            self._load_failed = True
            try:
                backup = self.path.with_name(f"config.broken.{int(time.time())}.json")
                self.path.replace(backup)
                log.warning("Повреждённый файл сохранён как %s — можно попробовать "
                           "восстановить настройки из него вручную", backup)
            except OSError:
                pass
            return
        if not isinstance(loaded, dict):
            log.warning("config.json содержит не объект, а %s — использую значения по умолчанию",
                       type(loaded).__name__)
            self._load_failed = True
            return
        self._old_version = int(loaded.get("config_version", 0) or 0)
        _merge(self.data, loaded)

    def save(self):
        """Атомарная запись: сначала во временный файл, потом переименование поверх
        основного. Обычная write_text может обрубиться на середине, если программа
        закроется или упадёт питание ровно в этот момент — тогда следующий запуск
        увидит битый JSON и (см. load()) потеряет все настройки. os.replace на одном
        диске атомарен, так что такого «наполовину записанного» файла не бывает."""
        try:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Не удалось сохранить config.json: %s", e)

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value
