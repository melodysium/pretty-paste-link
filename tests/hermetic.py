"""Import this first in any test module that runs the hotkey code: it keeps tests away from the developer's machine.

Without it, a test that makes the code report an error would write to the real log in ~/.cache/pretty-paste and pop a real
macOS notification. (This happened once: two "Could not update the label" banners from a test run.)
"""
import atexit
import shutil
import tempfile

from pretty_paste import config, notify

CACHE_DIR = tempfile.mkdtemp(prefix="pp-test-cache-")
atexit.register(shutil.rmtree, CACHE_DIR, ignore_errors=True)

REAL_NOTIFY_METHODS = list(config.DEFAULTS["notify"]["methods"])   # what a user gets, before it is blanked below
config.DEFAULTS["cache_dir"] = CACHE_DIR
config.DEFAULTS["notify"]["methods"] = []
SPAWNED: list = []


def _never_really_spawn(argv, env=None):
    SPAWNED.append(argv)


notify._spawn = _never_really_spawn
