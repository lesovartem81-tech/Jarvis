"""Точка входа для сборки .exe (PyInstaller).

Обычный `jarvis/__main__.py` использует относительный импорт (`from .main import
main`), который PyInstaller не всегда корректно разворачивает, когда точкой входа
указывают файл внутри пакета. Этот файл лежит вне пакета и импортирует абсолютно —
надёжнее для заморозки в один .exe.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from jarvis.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
