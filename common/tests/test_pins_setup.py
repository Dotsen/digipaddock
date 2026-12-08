"""pins_setup.sh: the root run of the installers' lock and models modes for the factory (KD-9627)."""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kd import factory_ops

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "common/install/pins_setup.sh"
TEXT = (ROOT / SCRIPT).read_text(encoding="utf-8")
BASH = shutil.which("bash")


def test_the_factory_runs_both_modes_through_the_script():
    catalog = factory_ops.load_catalog(
        str(ROOT / "common" / "coordination" / "factory.json")
    )
    assert catalog.mode("pins", "lock").run == (SCRIPT, "lock")
    assert catalog.mode("pins", "models").run == (SCRIPT, "models")
    assert (
        catalog.mode("pins", "lock").check is None
        or catalog.mode("pins", "lock").check == ()
    )
    assert os.access(ROOT / SCRIPT, os.X_OK)


def test_the_developer_reads_the_results_by_the_host_readers_name():
    roots = json.loads(
        (ROOT / "common" / "coordination" / "host-read.json").read_text(
            encoding="utf-8"
        )
    )["roots"]
    assert roots["pins"] == "/var/log/digipaddock-pins"
    assert "\nOUT=/var/log/digipaddock-pins\n" in TEXT
    # the host reader's group, never the agents': the folder 0750, each file 0640, whatever the runner's umask
    assert 'install -d -o root -g "$observe" -m 0750 "$OUT"' in TEXT
    assert TEXT.count("chmod 0640") == 2 and 'chown "root:$observe" "$tmp"' in TEXT


def test_each_mode_runs_the_installers_own_modes():
    cases = TEXT[TEXT.rindex("\ncase $mode in") :]
    assert (
        "take requirements-dev-lock.txt agents/dev/install/develop_setup.sh lock"
        in cases
    )
    assert (
        'take "requirements-$(uname -m).txt" common/install/hindsight_setup.sh lock'
        in cases
    )
    assert "take whisper-models.txt common/install/transcribe_setup.sh models" in cases
    assert "take hindsight-models.txt common/install/hindsight_setup.sh models" in cases


def _run(tmp_path: Path, mode: str, *, fail_hindsight: bool = False):
    repo, out = tmp_path / "repo", tmp_path / "pins"
    me = getpass.getuser()
    (repo / "common" / "install" / "lib").mkdir(parents=True, exist_ok=True)
    (repo / "agents" / "dev" / "install").mkdir(parents=True, exist_ok=True)
    (repo / "common" / "install" / "lib" / "naming.sh").write_text(
        f"kd_user() {{ echo {me}; }}\n", encoding="utf-8"
    )
    (repo / "agents" / "dev" / "install" / "develop_setup.sh").write_text(
        'echo "pytest==9.0.1 \\\\"; echo "    --hash=sha256:00"; echo "pip says hello" >&2\n',
        encoding="utf-8",
    )
    hindsight = (
        'echo "pip failed: no wheel" >&2; exit 1\n'
        if fail_hindsight
        else 'echo "$1 of hindsight"\n'
    )
    (repo / "common" / "install" / "hindsight_setup.sh").write_text(
        hindsight, encoding="utf-8"
    )
    (repo / "common" / "install" / "transcribe_setup.sh").write_text(
        f'echo "whisper_revision {"a" * 40} Systran/faster-whisper-medium"\n',
        encoding="utf-8",
    )
    text = (
        TEXT.replace("REPO=/opt/digipaddock\n", f"REPO={repo.as_posix()}\n")
        .replace("OUT=/var/log/digipaddock-pins\n", f"OUT={out.as_posix()}\n")
        .replace('[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }\n', "")
        .replace(
            "cd /\n", 'cd /\ninstall() { mkdir -p "${@: -1}"; }\nchown() { :; }\n', 1
        )
    )
    script = tmp_path / "pins.sh"
    script.write_text(text, encoding="utf-8", newline="\n")
    proc = subprocess.run(
        [BASH, str(script), mode], capture_output=True, text=True, timeout=60
    )
    return proc, out


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_lock_writes_each_result_whole_and_readable(tmp_path):
    proc, out = _run(tmp_path, "lock")
    assert proc.returncode == 0, proc.stderr
    arch = os.uname().machine
    assert (
        out / "requirements-dev-lock.txt"
    ).read_text() == "pytest==9.0.1 \\\n    --hash=sha256:00\n"
    assert (out / "requirements-dev-lock.txt.log").read_text() == "pip says hello\n"
    assert (out / f"requirements-{arch}.txt").read_text() == "lock of hindsight\n"
    for path in out.iterdir():
        assert path.stat().st_mode & 0o777 == 0o640, path
    assert "pins: requirements-dev-lock.txt — 2 lines" in proc.stdout
    assert "kd-host-read cat pins/requirements-dev-lock.txt" in proc.stdout
    assert not [p for p in out.iterdir() if p.name.startswith(".")]  # no temporary left


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_failed_step_keeps_the_file_before_and_says_why(tmp_path):
    arch = os.uname().machine
    _run(tmp_path, "lock")
    proc, out = _run(tmp_path, "lock", fail_hindsight=True)
    assert proc.returncode == 1
    assert (
        out / f"requirements-{arch}.txt"
    ).read_text() == "lock of hindsight\n"  # the run before's
    assert (
        f"pins: requirements-{arch}.txt — common/install/hindsight_setup.sh lock failed (exit 1)"
        in proc.stdout
    )
    assert "pip failed: no wheel" in proc.stdout
    assert (out / "requirements-dev-lock.txt").exists()  # the other step still ran


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_models_writes_the_commits(tmp_path):
    proc, out = _run(tmp_path, "models")
    assert proc.returncode == 0, proc.stderr
    assert (
        (out / "whisper-models.txt")
        .read_text()
        .startswith("whisper_revision " + "a" * 40)
    )
    assert (out / "hindsight-models.txt").read_text() == "models of hindsight\n"


@pytest.mark.skipif(BASH is None, reason="no bash")
@pytest.mark.parametrize("args", [[], ["install"], ["lock", "x"]])
def test_usage(args):
    proc = subprocess.run(
        [BASH, str(ROOT / SCRIPT), *args], capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 2 and "usage: pins_setup.sh lock|models" in proc.stderr
