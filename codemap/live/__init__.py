"""``codemap live`` -- run a Django project locally with an Inspect panel on top.

This half finds the project and starts it with the project's own Python;
``codemap_live.py`` is the half that runs inside it. Nothing in the project is
written: the middleware is added through a settings module on ``PYTHONPATH``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent


class LiveError(Exception):
    """Something the user has to fix or choose."""


def find_manage(root: Path, given: str | None) -> Path:
    if given:
        path = next((p for p in (Path(given), root / given) if p.exists()), Path(given)).resolve()
        path = path / "manage.py" if path.is_dir() else path
        if not path.is_file():
            raise LiveError(f"no manage.py at {path}")
        return path
    found = [p for pattern in ("manage.py", "*/manage.py", "*/*/manage.py") for p in sorted(root.glob(pattern))]
    if not found:
        raise LiveError("no manage.py found -- `codemap live` works with Django projects only")
    if len(found) > 1:
        choices = "\n".join(f'  codemap live "{p.parent.relative_to(root).as_posix()}"' for p in found)
        raise LiveError(f"more than one Django project here, choose one:\n{choices}")
    return found[0]


def find_settings(manage: Path) -> str:
    if name := os.environ.get("DJANGO_SETTINGS_MODULE"):
        return name
    m = re.search(r"DJANGO_SETTINGS_MODULE[\"']\s*,\s*[\"']([\w.]+)", manage.read_text(encoding="utf-8"))
    if not m:
        raise LiveError(f"{manage} names no settings module -- set DJANGO_SETTINGS_MODULE first")
    return m[1]


def find_python(root: Path, manage: Path) -> str:
    """The project's own interpreter: codemap's has no Django in it."""
    for folder in dict.fromkeys((manage.parent, root)):
        for venv in (".venv", "venv", "env"):
            for exe in ("Scripts/python.exe", "bin/python"):
                if (folder / venv / exe).is_file():
                    return str(folder / venv / exe)
    if found := shutil.which("python") or shutil.which("python3"):
        return found
    raise LiveError("no Python found for the project -- pass one with --python")


def command(root: Path, given: str | None, port: int, python: str | None) -> tuple[list[str], dict, Path]:
    manage = find_manage(root, given)
    env = {
        **os.environ,
        "CODEMAP_LIVE_ROOT": str(root),
        "CODEMAP_LIVE_SETTINGS": find_settings(manage),
        "DJANGO_SETTINGS_MODULE": "codemap_live_settings",
        "PYTHONPATH": os.pathsep.join(filter(None, (str(HERE), os.environ.get("PYTHONPATH")))),
    }
    argv = [python or find_python(root, manage), str(manage), "runserver", f"127.0.0.1:{port}"]
    return argv, env, manage.parent


def run(root: Path, given: str | None, port: int, python: str | None) -> int:
    argv, env, cwd = command(root, given, port, python)
    try:
        return subprocess.call(argv, env=env, cwd=cwd)
    except KeyboardInterrupt:
        return 0
