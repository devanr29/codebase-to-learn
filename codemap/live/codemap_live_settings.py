"""The target project's own settings plus codemap's middleware (``codemap live``)."""

import importlib
import os

from django.core.exceptions import ImproperlyConfigured

_project = importlib.import_module(os.environ["CODEMAP_LIVE_SETTINGS"])
globals().update({name: getattr(_project, name) for name in dir(_project) if name.isupper()})

if not globals().get("DEBUG"):
    raise ImproperlyConfigured("codemap live shows source code, so it only runs with DEBUG = True on your own computer.")

MIDDLEWARE = ["codemap_live.Panel", *globals().get("MIDDLEWARE", [])]
