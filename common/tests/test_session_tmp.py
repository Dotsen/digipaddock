"""kd.session_tmp: every session of an agent keeps Claude Code's temp files in a folder of its own (KD-9579)."""

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from kd import session_tmp

SCRIPT = Path(session_tmp.__file__).resolve()
posix_only = pytest.mark.skipif(
    os.name != "posix", reason="POSIX processes and signals"
)

# A stand-in for Claude Code 2.1.289: the --settings JSON goes into a file of its temp folder named by the settings'
# hash (the same for every session of an agent), which it removes when it exits; it runs until its stdin ends.
CLAUDE = """
import os, sys
folder = os.path.join(os.environ["CLAUDE_CODE_TMPDIR"], "claude-%d" % os.geteuid())
os.makedirs(folder, exist_ok=True)
path = os.path.join(folder, "claude-settings-b0651a419ad72318.json")
with open(path, "w") as f:
    f.write("{}")
print("ready", path, os.environ["TMPDIR"], flush=True)
sys.stdin.read()
os.remove(path)
"""


def _session(tmp_path, base):
    stub = tmp_path / "claude.py"
    stub.write_text(CLAUDE, encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, "-I", str(SCRIPT), str(base), sys.executable, "-I", str(stub)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _ready(proc):
    word, settings, tmpdir = proc.stdout.readline().split()
    assert word == "ready"
    return Path(settings), Path(tmpdir)


@posix_only
def test_two_sessions_of_an_agent_share_no_file(tmp_path):
    base = tmp_path / "tmp"
    base.mkdir()
    first, second = _session(tmp_path, base), _session(tmp_path, base)
    (one, one_dir), (two, two_dir) = _ready(first), _ready(second)
    assert one_dir != two_dir and one != two
    parent = base / f"kd-sessions-{os.geteuid()}"
    for settings, folder in ((one, one_dir), (two, two_dir)):
        assert folder.parent == parent and settings.is_relative_to(folder)
        assert session_tmp.OWN.fullmatch(folder.name)
        assert oct(folder.stat().st_mode & 0o777) == oct(0o700)
    assert oct(parent.stat().st_mode & 0o777) == oct(0o700)
    for proc in (first, second):
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0, proc.stderr.read()
    assert list(parent.iterdir()) == []  # each folder went with its session


@posix_only
def test_eight_parallel_sessions_one_ends_the_others_keep_their_files(tmp_path):
    base = tmp_path / "tmp"
    base.mkdir()
    sessions = [_session(tmp_path, base) for _ in range(8)]
    ready = [_ready(proc) for proc in sessions]
    assert len({folder for _, folder in ready}) == 8
    sessions[0].stdin.close()
    assert sessions[0].wait(timeout=30) == 0
    assert not ready[0][1].exists()
    for proc, (settings, folder) in zip(sessions[1:], ready[1:]):
        assert proc.poll() is None and settings.is_file() and folder.is_dir()
    for proc in sessions[1:]:
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0
    assert list((base / f"kd-sessions-{os.geteuid()}").iterdir()) == []


@posix_only
def test_a_stopped_session_passes_the_signal_on_and_takes_its_folder(tmp_path):
    base = tmp_path / "tmp"
    base.mkdir()
    proc = _session(tmp_path, base)
    _, folder = _ready(proc)
    proc.send_signal(signal.SIGTERM)  # the unit's stop
    assert proc.wait(timeout=30) == -signal.SIGTERM
    assert not folder.exists()


@posix_only
def test_the_childs_exit_code_is_the_sessions(tmp_path):
    code = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            str(tmp_path),
            sys.executable,
            "-c",
            "import sys; sys.exit(7)",
        ],
        timeout=30,
    ).returncode
    assert code == 7
    assert list((tmp_path / f"kd-sessions-{os.geteuid()}").iterdir()) == []


@posix_only
def test_leftovers_of_gone_sessions_go_by_age_and_a_live_one_stays(tmp_path):
    parent = Path(session_tmp.sessions_dir(str(tmp_path)))
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    old = 1_000_000.0
    for name in (
        f"{gone.pid}-old",
        f"{os.getpid()}-live",
        f"{gone.pid}-young",
        "stranger",
    ):
        (parent / name).mkdir()
        (parent / name / "claude-settings.json").write_text("{}")
    for name in (f"{gone.pid}-old", f"{os.getpid()}-live", "stranger"):
        os.utime(parent / name, (old, old))
    removed = session_tmp.sweep(str(parent), now=old + session_tmp.LEFTOVER_AGE + 1)
    assert removed == [f"{gone.pid}-old"]
    assert sorted(p.name for p in parent.iterdir()) == sorted(
        [f"{os.getpid()}-live", f"{gone.pid}-young", "stranger"]
    )


@posix_only
def test_a_foreign_or_open_sessions_folder_is_refused(tmp_path):
    parent = tmp_path / f"kd-sessions-{os.geteuid()}"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    with pytest.raises(OSError):
        session_tmp.sessions_dir(str(tmp_path))
    parent.rmdir()
    (tmp_path / "elsewhere").mkdir(mode=0o700)
    parent.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        session_tmp.sessions_dir(str(tmp_path))


@posix_only
def test_without_an_own_folder_the_session_still_starts(tmp_path):
    # a link someone put at the sessions folder: the session runs as before, on the shared temp folder
    (tmp_path / f"kd-sessions-{os.geteuid()}").symlink_to(tmp_path)
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            str(tmp_path),
            sys.executable,
            "-c",
            "import os; print(os.environ.get('CLAUDE_CODE_TMPDIR', 'shared'))",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={
            k: v for k, v in os.environ.items() if k not in session_tmp.VARIABLES
        },  # a Claude Code test run sets it
    )
    assert done.returncode == 0 and done.stdout.strip() == "shared"
    assert "no own temp folder" in done.stderr


@pytest.fixture
def handlers():
    saved = {each: signal.getsignal(each) for each in session_tmp.FORWARDED}
    yield
    for each, handler in saved.items():
        signal.signal(each, handler)


@posix_only
def test_a_stop_while_the_child_starts_reaches_the_child(
    tmp_path, monkeypatch, handlers
):
    real = subprocess.Popen

    def starting(argv, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)  # the unit's stop, before the child exists
        return real(argv, **kwargs)

    monkeypatch.setattr(session_tmp.subprocess, "Popen", starting)
    monkeypatch.setattr(session_tmp, "_detach_streams", lambda: None)
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    assert session_tmp.run(str(tmp_path), sleeper) == -signal.SIGTERM
    assert list((tmp_path / f"kd-sessions-{os.geteuid()}").iterdir()) == []


@posix_only
def test_a_stop_before_the_start_starts_nothing(tmp_path, monkeypatch, handlers):
    real = session_tmp.prepare

    def preparing(base):
        os.kill(os.getpid(), signal.SIGTERM)
        return real(base)

    monkeypatch.setattr(session_tmp, "prepare", preparing)
    marker = tmp_path / "ran"
    program = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]
    assert session_tmp.run(str(tmp_path), program) == -signal.SIGTERM
    assert not marker.exists()
    assert list((tmp_path / f"kd-sessions-{os.geteuid()}").iterdir()) == []


def test_usage_needs_absolute_paths(capsys):
    assert session_tmp.main(["tmp", "/bin/true"]) == 2
    assert session_tmp.main(["/tmp"]) == 2
    assert "usage" in capsys.readouterr().err
