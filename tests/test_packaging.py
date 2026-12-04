import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_wheel_contains_static_and_templates(tmp_path):
    if shutil.which("uv") is None:
        pytest.skip("uv not available; cannot build wheel")
    subprocess.run(
        ["uv", "build", "--wheel", "-o", str(tmp_path), str(ROOT)],
        check=True, capture_output=True,
    )
    wheels = list(tmp_path.glob("*.whl"))
    assert len(wheels) == 1
    names = set(zipfile.ZipFile(wheels[0]).namelist())
    for f in ("app/static/app.js", "app/static/app.css", "app/templates/index.html"):
        assert f in names, f
