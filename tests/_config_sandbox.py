"""Redirect the per-user config directory to a throwaway folder for the test process.

``config.config`` is a module-level singleton bound to ``platformdirs.user_config_dir`` at
import time, and several suites persist through it (CORS allowlist, theme, API key). Without
this sandbox a test run overwrites the developer's real ``config.json`` and API key file.

Every test module that imports application code imports this module first.
"""

import atexit
import shutil
import sys
import tempfile

import platformdirs

if "config" in sys.modules:
    raise RuntimeError("tests/_config_sandbox.py must be imported before the config module")

SANDBOX_DIR = tempfile.mkdtemp(prefix="nizi-pos-connector-tests-")
platformdirs.user_config_dir = lambda *_args, **_kwargs: SANDBOX_DIR
atexit.register(shutil.rmtree, SANDBOX_DIR, ignore_errors=True)
