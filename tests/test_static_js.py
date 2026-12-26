import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "ai_trader" / "app" / "static"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
@pytest.mark.parametrize("name", ["app.js", "desk.js", "academy.js", "kalshi.js", "hq.js", "theme.js", "sw.js", "chart3d.js", "hq3d.js"])
def test_app_scripts_parse(name):
    """A single syntax error stops the whole app from drawing, so check every script parses."""
    path = STATIC / name
    if not path.exists():
        pytest.skip(name)
    module = name in ("chart3d.js", "hq3d.js")
    cmd = ["node", "--input-type=module", "--check"] if module else ["node", "--check", str(path)]
    r = subprocess.run(cmd, input=path.read_text(encoding="utf-8") if module else None,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
