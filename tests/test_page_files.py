"""The page's own files: nothing from another site, the vendored ones intact, the app's page fixes current."""
import base64
import hashlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "static/index.html").read_text()


def test_the_page_loads_no_code_or_style_from_another_site():
    tags = re.findall(r"<(?:script|link)\b[^>]*?\b(?:src|href)=\"([^\"]+)\"", PAGE)
    assert tags and not [t for t in tags if re.match(r"(https?:)?//", t)]


def test_vendored_files_match_their_integrity():
    found = re.findall(r'"/(assets/vendor/[^"]+)"\s+integrity="sha384-([^"]+)"', PAGE)
    assert len(found) == 4
    for path, want in found:
        assert base64.b64encode(hashlib.sha384((ROOT / path).read_bytes()).digest()).decode() == want, path


def test_the_offline_copy_keeps_them():
    worker = (ROOT / "static/sw.js").read_text()
    for path in (ROOT / "assets/vendor").iterdir():
        assert f'"/assets/vendor/{path.name}"' in worker


@pytest.mark.skipif(not (ROOT / "ios/Thursday/Thursday").exists(), reason="the app isn't in the server image")
def test_page_fixes_are_the_apps():
    done = subprocess.run([sys.executable, str(ROOT / "scripts/page_fixes.py"), "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
