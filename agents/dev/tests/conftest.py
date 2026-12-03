import os
import sys

import pytest
from pathlib import Path
# The host's names: the synthetic naming.json, set before kd.naming is first imported.
os.environ["KD_NAMING_JSON"] = str(Path(__file__).resolve().parents[3] / "common" / "tests" / "fixtures" / "host" / "naming.json")

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))                        # the dev_agent/ package
sys.path.insert(0, str(HERE.parents[1] / "common"))  # the kd/ package
sys.path.insert(0, str(HERE / "tests"))              # shared test helpers (test_forge_read.make_opener) under --import-mode=importlib


# Set at import too: modules read the registries (which render @host:…@) while being collected.
os.environ["KD_HOST_JSON"] = str(Path(__file__).resolve().parents[3] / "common" / "tests" / "fixtures" / "host" / "host.json")


@pytest.fixture(autouse=True)
def _host_json(monkeypatch):
    """Deployment values come from the release tree's host/host.json; tests use the synthetic one."""
    monkeypatch.setenv("KD_HOST_JSON", str(Path(__file__).resolve().parents[3] / "common" / "tests" / "fixtures" / "host" / "host.json"))


@pytest.fixture(autouse=True)
def _green_target(monkeypatch):
    """kd-merge reads the cabinet's verdict of the target and asks its check after a merge (KD-9573): no cabinet in
    tests — the target is not red unless a test says so, and the ask goes nowhere."""
    from kd.cabinet import client

    monkeypatch.setattr(client, "devcheck_main_state", lambda project, client=None: {"state": ""})
    monkeypatch.setattr(client, "devcheck_main", lambda request, client=None: {})
