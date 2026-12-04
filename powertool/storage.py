"""Private run state for the independent release."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def app_data(explicit=None):
    return Path(explicit or (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "GPTPowerTool")).resolve()


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def read_json(path, default):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default
