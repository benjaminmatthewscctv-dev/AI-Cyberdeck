"""The dashboards are single HTML files with inline scripts. One syntax error stops the whole page, and nothing
else in the suite would notice, so parse every inline script with node when it is installed."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "guardian" / "static"


@pytest.mark.parametrize("page", sorted(p.name for p in STATIC.glob("*.html")))
def test_inline_scripts_parse(page, tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    scripts = re.findall(r"<script>(.*?)</script>", (STATIC / page).read_text(encoding="utf-8"), re.S)
    for i, js in enumerate(scripts):
        f = tmp_path / f"{page}.{i}.js"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{page} script {i}: {r.stderr[:400]}"
