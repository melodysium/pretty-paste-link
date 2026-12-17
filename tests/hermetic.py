"""Import this first in any test module that runs the hotkey code: it keeps tests away from the developer's machine.

Without it, a test that makes the code report an error would write to the real log in ~/.cache/pretty-paste-link and pop a real
macOS notification. (This happened once: two "Could not update the label" banners from a test run.)
"""
import atexit
import os
import shutil
import tempfile

from pretty_paste_link import config, notify

CACHE_DIR = tempfile.mkdtemp(prefix="pp-test-cache-")
atexit.register(shutil.rmtree, CACHE_DIR, ignore_errors=True)

REAL_NOTIFY_METHODS = list(config.DEFAULTS["notify"]["methods"])   # what a user gets, before it is blanked below
config.DEFAULTS["cache_dir"] = CACHE_DIR
config.DEFAULTS["notify"]["methods"] = []
SPAWNED: list = []


def _never_really_spawn(argv, env=None):
    SPAWNED.append(argv)


notify._spawn = _never_really_spawn
REAL_HELPER_SAYS = notify._helper_says
notify._helper_says = lambda argv, timeout=3.0: "posted"   # never start a real helper (a test may only use a fake one it made itself)

# Never read the developer's own config either (an explicit --config still wins, as it should).
_empty = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
_empty.close()
atexit.register(os.unlink, _empty.name)
os.environ["PRETTY_PASTE_LINK_CONFIG"] = _empty.name   # unconditionally: a developer's own exported config must not leak into a test run
