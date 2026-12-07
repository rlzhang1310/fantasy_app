"""Load ``.env`` from the repository root before any module reads its settings.

Plain ``KEY=value`` lines; ``#`` comments and blank lines are ignored, and surrounding quotes are
stripped. A variable already set in the process environment always wins, and an empty value is
treated as unset. ``FANTASY_NO_DOTENV=1`` skips the file (the test suite sets it). The file is
gitignored and is read only by the backend; nothing in it reaches the browser.
"""

import os
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key and value and key not in os.environ:
            os.environ[key] = value


if os.environ.get("FANTASY_NO_DOTENV") != "1":
    _load_dotenv(Path(__file__).resolve().parents[3] / ".env")
