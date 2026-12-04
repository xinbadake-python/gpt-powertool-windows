"""Build a locally selected image with the pinned Dream Skin renderer."""
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .storage import write_json

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "assets" / "default"
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
MAX_IMAGE = 16 * 1024 * 1024


def build(data, image=None):
    node = shutil.which("node.exe") or shutil.which("node")
    if not node:
        raise FileNotFoundError("Install Node.js to build a custom background.")
    data.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="theme-",dir=data) as work:
        folder = Path(work)
        preset = json.loads((DEFAULT / "theme.json").read_bytes())
        selected = Path(image).resolve(strict=True) if image else DEFAULT / preset["image"]
        if selected.suffix.lower() not in IMAGES:
            raise ValueError("Choose a PNG, JPEG, or WebP image.")
        with selected.open("rb") as source:
            contents = source.read(MAX_IMAGE + 1)
        if not contents or len(contents) > MAX_IMAGE:
            raise ValueError("Choose an image below 16 MB.")
        preset["image"] = "background" + selected.suffix.lower()
        (folder / preset["image"]).write_bytes(contents)
        shutil.copyfile(DEFAULT / "theme.css", folder / "theme.css")
        write_json(folder / "theme.json", preset)
        target = folder / "payload.js"
        completed = subprocess.run([node, str(ROOT / "build-theme.mjs"), str(folder), str(target)],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                   cwd=folder, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if completed.returncode:
            raise ValueError("This image or theme could not be loaded by the background renderer.")
        return target.read_text(encoding="utf-8")
