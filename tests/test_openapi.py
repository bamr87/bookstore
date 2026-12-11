import subprocess
import sys

from .conftest import ROOT


def test_committed_openapi_document_is_current():
    result = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_openapi.py"), "--check"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
