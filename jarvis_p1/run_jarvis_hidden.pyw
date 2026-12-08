"""Точка входа для автозапуска Windows.

Расширение .pyw заставляет pythonw.exe запустить это без консольного окна.
Сам добавляет папку проекта в sys.path, поэтому не зависит от того, какая
«рабочая папка» окажется у процесса при старте Windows (в отличие от
`python -m jarvis`, который такую зависимость имеет).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from jarvis.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["--start-hidden"]))
