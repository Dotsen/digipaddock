"""KD-9510: the host reader's grant on a host.read catalog directory made after host.read was installed.

On a new host the sysadmin's host.read setup ran before servers.execute made admin-proposals (capabilities install in
name order), found nothing to grant, and its check then failed on the directory servers.execute had just made.
"""

import getpass
import shutil
import subprocess
from pathlib import Path

import pytest

from kd import bootstrap

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "common/install/lib/host_read.sh"
HOST_READ = (ROOT / "common/install/host_read_setup.sh").read_text(encoding="utf-8")
EXEC_SETUP = (ROOT / "agents/sysadmin/install/exec_setup.sh").read_text(
    encoding="utf-8"
)
BASH = shutil.which("bash")
RUNS = BASH is not None and Path("/usr/bin/python3").exists()

# host.read's install, as host_read_setup.sh runs it over GRANT_DIRS
HOST_READ_LOOP = 'for d in admin-proposals; do [ -d "$LIB/$d" ] || continue; kd_host_read_grant "$LIB/$d"; done'


def _tree(tmp_path):
    """A tree with the real lib and an acl_walk.py that records what it was asked to grant."""
    (tmp_path / "common/install/lib").mkdir(parents=True)
    (tmp_path / "common/kd").mkdir(parents=True)
    shutil.copy(LIB, tmp_path / "common/install/lib/host_read.sh")
    log = tmp_path / "granted"
    (tmp_path / "common/kd/acl_walk.py").write_text(
        f"import sys\nopen({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n",
        encoding="utf-8",
    )
    return log


def _run(tmp_path, observe, body):
    script = (
        f'set -euo pipefail\nkd_user() {{ {observe}; }}\n. "{tmp_path}/common/install/lib/host_read.sh"\n'
        f'LIB="{tmp_path}/lib"\nmkdir -p "$LIB"\n{body}\n'
    )
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True)


@pytest.mark.skipif(not RUNS, reason="no bash or /usr/bin/python3")
def test_a_directory_made_after_host_read_gets_the_grant_from_its_maker(tmp_path):
    log = _tree(tmp_path)
    me = getpass.getuser()
    # host.read first: no directory yet, nothing granted; then servers.execute makes it and grants it
    proc = _run(
        tmp_path,
        f"echo {me}",
        HOST_READ_LOOP
        + '\nmkdir "$LIB/admin-proposals"\nkd_host_read_grant "$LIB/admin-proposals"',
    )
    assert proc.returncode == 0, proc.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"{tmp_path}/lib/admin-proposals {me}"
    ]


@pytest.mark.skipif(not RUNS, reason="no bash or /usr/bin/python3")
def test_host_read_grants_a_directory_that_is_already_there(tmp_path):
    log = _tree(tmp_path)
    me = getpass.getuser()
    proc = _run(
        tmp_path, f"echo {me}", 'mkdir "$LIB/admin-proposals"\n' + HOST_READ_LOOP
    )
    assert proc.returncode == 0, proc.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"{tmp_path}/lib/admin-proposals {me}"
    ]


@pytest.mark.skipif(not RUNS, reason="no bash or /usr/bin/python3")
def test_no_host_reader_yet_is_no_grant_and_no_failure(tmp_path):
    # a creator installed before any host.read: the reader's own install grants the directory later
    log = _tree(tmp_path)
    proc = _run(
        tmp_path,
        "echo kd-no-such-user-9510",
        'mkdir "$LIB/x"\nkd_host_read_grant "$LIB/x"',
    )
    assert proc.returncode == 0, proc.stderr
    assert not log.exists()


@pytest.mark.skipif(not RUNS, reason="no bash or /usr/bin/python3")
def test_an_unreadable_name_fails_closed(tmp_path):
    log = _tree(tmp_path)
    proc = _run(tmp_path, "return 1", 'mkdir "$LIB/x"\nkd_host_read_grant "$LIB/x"')
    assert proc.returncode != 0
    assert not log.exists()


def _function(text, name):
    start = text.index(f"\n{name}() {{")
    return text[start : text.index("\n}\n", start)]


def test_host_read_setup_grants_through_the_shared_helper():
    assert '. "$REPO/common/install/lib/host_read.sh"' in HOST_READ
    assert 'kd_host_read_grant "$LIB/$d"' in HOST_READ
    assert '"$KD_ACL_WALK_PY" "$1" "$observe"' in LIB.read_text(encoding="utf-8")


def test_servers_execute_grants_admin_proposals_right_after_making_it():
    assert ". /opt/digipaddock/common/install/lib/host_read.sh" in EXEC_SETUP
    install = _function(EXEC_SETUP, "install_all")
    made = install.index('install -d -o "$user" -g "$cabinet" -m 2750 "$PROPOSALS"')
    assert made < install.index('kd_host_read_grant "$PROPOSALS"')


# Who makes each host.read directory under /var/lib/digipaddock: the base phase's installers run before any agent
# (and so before any host.read install); a directory an agent's module makes grants the reader itself.
MAKERS = {
    "admin-proposals": ("agents/sysadmin/install/exec_setup.sh", "agent"),
    "attention": ("common/install/stage_setup.sh", "base"),
    "release": ("common/install/stage_setup.sh", "base"),
    "boss-promotions/grants": ("common/install/cabinet_setup.sh", "base"),
    "boss-promotions/proposals": ("common/install/cabinet_setup.sh", "base"),
}


def test_every_host_read_directory_has_a_maker_that_runs_before_or_grants():
    granted = set(HOST_READ.split("GRANT_DIRS=(", 1)[1].split(")", 1)[0].split())
    assert granted == set(MAKERS)  # a new catalog directory needs its row here
    assert bootstrap.PHASES.index("base") < bootstrap.PHASES.index("agents")
    for directory, (script, phase) in MAKERS.items():
        text = (ROOT / script).read_text(encoding="utf-8")
        if phase == "agent":
            assert "kd_host_read_grant" in text, script
