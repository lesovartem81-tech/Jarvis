from __future__ import annotations
import io
import os
import shutil
import urllib.request
import zipfile
from pathlib import Path

URL = "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"
root = Path(os.environ.get("APPDATA", Path.home())) / "Jarvis"
target = root / "vosk-model-small-ru-0.22"

if target.exists() and (target / "conf").exists():
    print(f"Vosk model already installed: {target}")
    raise SystemExit(0)

root.mkdir(parents=True, exist_ok=True)
zip_path = root / "vosk-model-small-ru-0.22.zip"
print("Downloading Vosk Russian small model (~50 MB)...")
try:
    urllib.request.urlretrieve(URL, zip_path)
except OSError as e:
    print(f"Download failed: {e}")
    print(f"Download manually and unpack into: {root}")
    print("URL:", URL)
    raise SystemExit(1)
print("Extracting...")
try:
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(root)
except zipfile.BadZipFile:
    print("Downloaded file is not a valid zip (interrupted download?). Delete it and retry:")
    print(zip_path)
    raise SystemExit(1)
try:
    zip_path.unlink()
except OSError:
    pass
if not (target / "conf").exists():
    print("Extraction finished, but expected folder structure was not found.")
    print(f"Check contents of: {root}")
    raise SystemExit(1)
print(f"Installed: {target}")
