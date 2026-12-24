"""The roster script writes who owns the business, who measures and who may test."""
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/access.py"


@pytest.fixture
def roster(tmp_path, monkeypatch):
    (tmp_path / "deploy").mkdir()
    (tmp_path / "data").mkdir()
    env = tmp_path / ".env"
    env.write_text("WAHA_PHONE=70000000009\nJWT_SECRET=a=b\nOWNER_NUMBERS=1\nWAHA_AUDIENCE=2\n")
    script = tmp_path / "deploy/access.py"
    script.write_text(SCRIPT.read_text())
    monkeypatch.setattr("subprocess.run", Mock())

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["access.py", *args])
        runpy.run_path(str(script), run_name="__main__")
        return dict(line.split("=", 1) for line in env.read_text().splitlines())

    return run


def test_several_owners(roster):
    values = roster("--owner", "+7 000 000 00 01", "--owner", "70000000002", "--master", "70000000003",
                    "--client", "70000000004")
    assert values["OWNER_NUMBERS"] == "70000000001,70000000002"
    assert values["MANAGER_WHATSAPP_NUMBERS"] == "70000000001,70000000002,70000000003"
    assert values["WAHA_AUDIENCE"] == "70000000004" and values["JWT_SECRET"] == "a=b"
    assert subprocess.run.call_args.args[0][-3:] == ["api", "worker", "projects"]  # Each of them reads the list when it starts.


def test_company_number_cannot_be_an_owner(roster):
    with pytest.raises(SystemExit):
        roster("--owner", "70000000001", "--owner", "70000000009")
