"""Собирает jarvis.ico (несколько размеров) для иконки .exe — тот же орб, что в трее."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis.tray import _make_image  # noqa: E402

sizes = [16, 24, 32, 48, 64, 128, 256]
base = _make_image(256)
out = Path(__file__).resolve().parent / "jarvis.ico"
base.save(out, format="ICO", sizes=[(s, s) for s in sizes])
print(f"Иконка сохранена: {out}")
