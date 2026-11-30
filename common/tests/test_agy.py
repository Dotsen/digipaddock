"""KD-9502: the Antigravity CLI for the council's Gemini critics — agy_setup.sh and kd-agy (login, probe)."""

import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from kd import (
    agy,
    bootstrap,
    factory_ops,
    install_catalog,
    install_spec,
    naming,
    policy,
)
from kd.cabinet import api  # noqa: F401 — first: councils is imported through it
from kd.cabinet import councils

ROOT = Path(__file__).resolve().parents[2]
SETUP = (ROOT / "common/install/agy_setup.sh").read_text(encoding="utf-8")


# --- agy_setup.sh: the pinned archive, checked before anything is taken from it ------------------------------------


def _function(name):
    return SETUP.split(f"\n{name}() {{", 1)[1].split("\n}", 1)[0]


def test_the_installer_names_the_same_place():
    assert SETUP.startswith("#!/usr/bin/env bash\n") and "set -euo pipefail" in SETUP
    assert (
        f"\nDIR={agy.DIR}\n" in SETUP
        and "\nBIN=$DIR/agy\n" in SETUP
        and agy.BIN == agy.DIR + "/agy"
    )
    assert '[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }' in SETUP
    assert "  install|check) ;;" in SETUP
    assert agy.HINT == "agy_setup.sh install"


def test_install_checks_the_archive_before_it_takes_the_binary_out_of_it():
    body = _function("install_bin")
    pinned = _function("pinned")
    assert (
        "version=$(catalog agy)" in pinned
        and 'want=$(catalog "agy_sha512_$key")' in pinned
    )
    assert "x86_64) key=amd64 path=linux-x64/cli_linux_x64.tar.gz ;;" in pinned
    assert "aarch64) key=arm64 path=linux-arm/cli_linux_arm64.tar.gz ;;" in pinned
    assert (
        "\nRELEASES=https://storage.googleapis.com/antigravity-public/antigravity-cli\n"
        in SETUP
    )
    assert '"$RELEASES/$version/$path"' in body and "--proto '=https'" in body
    check = body.index('if [ "$(sha "$tmp")" != "$want" ]; then')
    extract = body.index('tar -xzOf "$tmp" "$MEMBER" > "$bin"')
    assert (
        check
        < extract
        < body.index('chmod 0755 "$bin"')
        < body.index('mv -fT "$bin" "$BIN"')
    )
    assert (
        'tmp=$(mktemp -p "$DIR" .agy-archive.XXXXXX)' in body
        and 'bin=$(mktemp -p "$DIR" .agy.XXXXXX)' in body
    )
    assert 'install -d -o root -g root -m 0755 "$DIR"' in body
    assert '[ ! -L "$DIR" ]' in body.split("install -d", 1)[0]
    assert "sha512sum" in SETUP
    # root never runs what it downloaded: neither the vendor's script nor the binary; tar writes no path
    assert "| bash" not in SETUP and "install.sh" not in SETUP
    assert not re.search(r'^\s*(exec\s+)?"?\$\{?(tmp|bin|BIN)\b', SETUP, re.M)
    assert re.findall(r"tar -x\S*", SETUP) == ["tar -xzOf", "tar -xzOf"]


def test_check_changes_nothing():
    body = _function("check")
    assert 'echo "agy: ok ($version)"' in body and "exit 1" in body
    for change in ("install ", "curl", "mv ", "chmod", "chown", "rm ", "ln "):
        assert change not in body, change


HARNESS = r"""
log() { printf '%s\n' "$*" >> "$KD_LOG"; }
id() { echo 0; }
uname() { echo "$KD_MACHINE"; }
kd_cmd() { echo kd-agy; }
stat() { case $3 in /opt/digipaddock-agy) echo "$KD_DIR" ;; */agy) echo "$KD_BIN" ;; */agy.tar.gz) echo "$KD_ARCHIVE" ;; *) log "stat $*" ;; esac; }
sha512sum() { case $1 in */agy.tar.gz) echo "$KD_SHA  $1" ;; *) echo "$KD_DOWNLOAD  $1" ;; esac; }
/usr/bin/python3() { case ${*: -1} in agy) echo 1.5.20-6722198040346624 ;; agy_sha512_amd64) echo "$KD_WANT" ;; *) return 2 ;; esac; }
tar() { [ "$KD_MEMBER" = yes ] && echo binary; }
cmp() { cat > /dev/null; [ "$KD_SAME" = yes ]; }
readlink() { echo "$KD_LINK"; }
install() { log "install $*"; }
mktemp() { case $3 in .agy-archive.*) echo "$KD_TMP/.agy-archive.test" ;; *) echo "$KD_TMP/.agy.test" ;; esac; }
curl() { log "curl $*"; }
chown() { log "chown $*"; }
chmod() { log "chmod $*"; }
mv() { log "mv $*"; }
rm() { log "rm $*"; }
ln() { log "ln $*"; }
. common/install/agy_setup.sh "$KD_MODE"
"""
WANT = "a" * 128
ROOT_BIN = "root:root 755 regular file"
ROOT_ARCHIVE = "root:root 644 regular file"
LINKED = "/opt/digipaddock/common/bin/kd-agy"

BASH = next(
    (
        c
        for c in (r"C:\Program Files\Git\bin\bash.exe", shutil.which("bash"))
        if c and Path(c).exists()
    ),
    None,
)
needs_bash = pytest.mark.skipif(BASH is None, reason="no working bash")


def _setup(
    tmp_path,
    mode,
    *,
    binary=ROOT_BIN,
    archive=ROOT_ARCHIVE,
    sha=WANT,
    download=WANT,
    same="yes",
    member="yes",
    directory="root:root 755 directory",
    machine="x86_64",
    link=LINKED,
):
    log = tmp_path / "log"
    lib = tmp_path / "opt/digipaddock/common/install/lib"
    lib.mkdir(parents=True)
    (lib / "naming.sh").write_text(": # stand-in\n", encoding="utf-8")
    script = HARNESS.replace(
        ". common/install/agy_setup.sh",
        '. <(sed \'s#"$REPO/common/install/lib/naming.sh"#'
        + (lib / "naming.sh").as_posix()
        + "#' common/install/agy_setup.sh)",
    )
    env = {
        **os.environ,
        "KD_LOG": log.as_posix(),
        "KD_MODE": mode,
        "KD_DIR": directory,
        "KD_BIN": binary,
        "KD_ARCHIVE": archive,
        "KD_SHA": sha,
        "KD_DOWNLOAD": download,
        "KD_WANT": WANT,
        "KD_MACHINE": machine,
        "KD_SAME": same,
        "KD_MEMBER": member,
        "KD_LINK": link,
        "KD_TMP": tmp_path.as_posix(),
    }
    proc = subprocess.run(
        [BASH, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return proc, log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@needs_bash
def test_setup_check_accepts_the_pinned_root_binary(tmp_path):
    proc, steps = _setup(tmp_path, "check")
    assert (proc.returncode, proc.stdout, steps) == (
        0,
        "agy: ok (1.5.20-6722198040346624)\n",
        [],
    ), proc.stderr


@needs_bash
@pytest.mark.parametrize(
    "change, why",
    [
        pytest.param(
            {"binary": "digi-dev:digi-dev 755 regular file"},
            "agy: must be a file root:root 755",
            id="agent-owned",
        ),
        pytest.param(
            {"binary": "root:root 777 symbolic link"},
            "agy: must be a file root:root 755",
            id="link",
        ),
        pytest.param({"binary": ""}, "agy: must be a file root:root 755", id="missing"),
        pytest.param(
            {"same": "no"},
            "agy: not the antigravity of /opt/digipaddock-agy/agy.tar.gz",
            id="another-binary",
        ),
        pytest.param(
            {"archive": ""}, "agy.tar.gz: must be a file root:root 644", id="no-archive"
        ),
        pytest.param(
            {"sha": "c" * 128},
            "not Antigravity CLI 1.5.20-6722198040346624 of versions.json (sha512)",
            id="another-build",
        ),
        pytest.param(
            {"directory": "digi:digi 755 directory"},
            "/opt/digipaddock-agy: must be a directory",
            id="dir",
        ),
        pytest.param(
            {"link": ""},
            "kd-agy: must link to /opt/digipaddock/common/bin/kd-agy",
            id="no-command",
        ),
        pytest.param(
            {"machine": "riscv64"},
            "no pinned Antigravity CLI build for riscv64",
            id="architecture",
        ),
    ],
)
def test_setup_check_refuses_what_a_critic_must_not_exec(tmp_path, change, why):
    proc, steps = _setup(tmp_path, "check", **change)
    assert proc.returncode == 1 and why in proc.stderr, proc.stderr
    assert steps == []  # a check changes nothing


@needs_bash
def test_setup_install_keeps_the_pinned_binary(tmp_path):
    proc, steps = _setup(tmp_path, "install")
    assert proc.returncode == 0, proc.stderr
    assert steps == [
        "install -d -o root -g root -m 0755 /opt/digipaddock-agy",
        f"ln -sfn {LINKED} /usr/local/bin/kd-agy",
    ]


@needs_bash
def test_setup_install_replaces_another_build_with_the_checked_download(tmp_path):
    # the check after the install still sees the stand-in's old sha512: exit 1 is the harness, the steps are the point
    proc, steps = _setup(tmp_path, "install", sha="c" * 128)
    tmp, bin_ = (
        (tmp_path / ".agy-archive.test").as_posix(),
        (tmp_path / ".agy.test").as_posix(),
    )
    assert steps == [
        "install -d -o root -g root -m 0755 /opt/digipaddock-agy",
        f"curl -fsSL --proto =https --retry 3 -o {tmp} https://storage.googleapis.com/antigravity-public/"
        "antigravity-cli/1.5.20-6722198040346624/linux-x64/cli_linux_x64.tar.gz",
        f"chown root:root {tmp} {bin_}",
        f"chmod 0644 {tmp}",
        f"chmod 0755 {bin_}",
        f"mv -fT {tmp} /opt/digipaddock-agy/agy.tar.gz",
        f"mv -fT {bin_} /opt/digipaddock-agy/agy",
        f"ln -sfn {LINKED} /usr/local/bin/kd-agy",
    ], proc.stderr


@needs_bash
@pytest.mark.parametrize(
    "change, why",
    [
        pytest.param(
            {"download": "d" * 128},
            "the download's sha512 is not the one of versions.json",
            id="sha512",
        ),
        pytest.param(
            {"download": WANT, "member": "no"},
            "no antigravity in the archive",
            id="no-member",
        ),
    ],
)
def test_setup_install_never_installs_an_unchecked_download(tmp_path, change, why):
    proc, steps = _setup(tmp_path, "install", archive="", **change)
    assert proc.returncode == 1 and why in proc.stderr, proc.stderr
    assert not any(
        step.startswith(("mv ", "chmod ", "chown ", "ln ")) for step in steps
    )
    assert (
        steps[-1]
        == f"rm -f {tmp_path.as_posix()}/.agy-archive.test {tmp_path.as_posix()}/.agy.test"
    )


def test_versions_pin_the_archive_per_architecture():
    pinned = install_catalog.versions()
    assert re.fullmatch(r"\d+\.\d+\.\d+-\d+", pinned["agy"])
    assert all(
        re.fullmatch(r"[0-9a-f]{128}", pinned[f"agy_sha512_{a}"])
        for a in ("amd64", "arm64")
    )


def test_it_is_a_component_the_factory_installs():
    assert "agy" in install_spec.COMPONENTS
    assert bootstrap.COMPONENTS["agy"] == (
        "common/install/agy_setup.sh",
        "check",
        "install",
    )
    catalog = factory_ops.load_catalog()
    assert catalog.mode("agy", "install").run == (
        "common/install/agy_setup.sh",
        "install",
    )
    assert catalog.mode("agy", "install").check == (
        "common/install/agy_setup.sh",
        "check",
    )
    assert catalog.mode("agy", "check").run == ("common/install/agy_setup.sh", "check")


# --- kd-agy -------------------------------------------------------------------------------------------------------


def test_the_agents_are_the_council_pools():
    assert set(agy.AGENTS) == set(councils.POOLS.values())
    assert agy.user_of("dev", "digi") == "digi-dev"
    with pytest.raises(agy.AgyError):
        agy.user_of("sysadmin", "digi")


def test_agy_runs_as_the_user_with_a_clean_environment():
    env = agy.environment("digi-dev", "/home/digi-dev")
    argv = agy.command("digi-dev", env, agy.probe_args())
    assert argv[:6] == ["runuser", "-u", "digi-dev", "--", "/usr/bin/env", "-i"]
    assert "HOME=/home/digi-dev" in argv and "AGY_CLI_DISABLE_AUTO_UPDATE=true" in argv
    assert "PATH=/usr/bin:/bin" in argv and not any(a.startswith("TERM=") for a in argv)
    assert argv[argv.index(agy.BIN) :] == [
        agy.BIN,
        "-p",
        agy.PROMPT,
        "--output-format",
        "json",
    ]
    assert "TERM=xterm" in agy.command(
        "digi-dev", agy.environment("digi-dev", "/h", "xterm"), []
    )


@pytest.mark.parametrize(
    "stdout, ok, status",
    [
        (
            json.dumps(
                {"status": "SUCCESS", "response": "pong", "usage": {"total_tokens": 9}}
            ),
            True,
            "SUCCESS",
        ),
        (json.dumps({"status": "SUCCESS", "response": "  "}), False, "SUCCESS"),
        (
            json.dumps(
                {"status": "ERROR", "response": "", "error": "authentication required"}
            ),
            False,
            "ERROR",
        ),
        ("Please sign in: https://accounts.example.test/…", False, ""),
        ("[]", False, ""),
    ],
)
def test_verdict_reads_the_json_envelope(stdout, ok, status):
    seen = agy.verdict(stdout)
    assert (seen["ok"], seen["status"]) == (ok, status)


class _Runs:
    def __init__(self, answer, code=0):
        self.calls, self.answer, self.code = [], answer, code

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        tail = argv[argv.index(agy.BIN) + 1 :]
        if tail == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "1.5.20\n", "")
        if tail == ["models"]:
            return subprocess.CompletedProcess(
                argv, 0, "gemini-x-pro   Gemini X Pro\n", ""
            )
        return subprocess.CompletedProcess(argv, self.code, self.answer, "")


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    made = tmp_path / "scratch"
    made.mkdir()
    monkeypatch.setattr(agy, "_scratch", lambda user: str(made))
    home = tmp_path / "home"
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (home / ".gemini" / "antigravity-cli" / "settings.json").write_text(
        "{}", encoding="utf-8"
    )
    monkeypatch.setattr(naming, "home", lambda user: str(home))
    return made


def test_probe_runs_without_a_terminal_and_reports_the_answer(scratch):
    runs, out = (
        _Runs(
            json.dumps(
                {"status": "SUCCESS", "response": "pong", "usage": {"total_tokens": 9}}
            )
        ),
        io.StringIO(),
    )
    assert agy.probe("dev", run=runs, prefix="digi", out=out) == 0
    for argv, kw in runs.calls:
        assert (
            kw["stdin"] is subprocess.DEVNULL
            and kw["start_new_session"] is True
            and kw["cwd"] == str(scratch)
        )
        assert argv[2] == "digi-dev"
    text = out.getvalue()
    assert "agy -p: exit 0, status SUCCESS" in text and "response: pong" in text
    assert "gemini-x-pro" in text and 'usage: {"total_tokens": 9}' in text
    assert (
        "~/.gemini of digi-dev: antigravity-cli/, antigravity-cli/settings.json" in text
    )  # names, never contents
    assert text.rstrip().endswith("kd-agy probe dev: ok")
    assert not scratch.exists()  # agy's workspace removed


@pytest.mark.parametrize(
    "answer, code",
    [
        (
            json.dumps(
                {"status": "ERROR", "response": "", "error": "authentication required"}
            ),
            1,
        ),
        (json.dumps({"status": "SUCCESS", "response": "pong"}), 1),
        ("", 124),
    ],
)
def test_probe_fails_on_anything_but_an_answer(scratch, answer, code):
    out = io.StringIO()
    assert agy.probe("analyst", run=_Runs(answer, code), prefix="digi", out=out) == 1
    assert out.getvalue().rstrip().endswith("kd-agy probe analyst: failed")


def test_probe_reports_a_timeout(scratch):
    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    out = io.StringIO()
    assert agy.probe("dev", run=run, prefix="digi", out=out) == 1
    assert "timed out after 300 s" in out.getvalue()


def test_login_is_interactive_as_the_user(scratch, monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    runs = _Runs("")
    assert agy.login("analyst", run=runs, prefix="digi") == 0
    ((argv, kw),) = runs.calls
    assert (
        argv[2] == "digi-analyst"
        and argv[-1] == agy.BIN
        and "TERM=xterm-256color" in argv
    )
    assert "stdin" not in kw and "capture_output" not in kw  # the owner's terminal


def test_main_refuses_usage_and_unknown_agents(monkeypatch, capsys):
    assert agy.main([]) == 2 and agy.main(["logout", "dev"]) == 2
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os.path, "isfile", lambda p: True)
    assert agy.main(["probe", "boss"]) == 2
    assert "no council pool runs as 'boss'" in capsys.readouterr().err


# --- agent sessions never see agy's login ----------------------------------------------------------------------------


def test_sessions_are_denied_the_gemini_state():
    assert (
        ".gemini/**" in policy.HOME_READ_DENY and ".gemini/**" in policy.HOME_EDIT_DENY
    )
    assert (
        ".gemini" in policy.HOME_SANDBOX_DENY_READ
        and ".gemini" in policy.HOME_SANDBOX_DENY_WRITE
    )
    fixture = json.loads(
        (ROOT / "common/tests/fixtures/policy/dev.policy.json").read_text(
            encoding="utf-8"
        )
    )
    assert "Read(//home/digi-dev/.gemini/**)" in json.dumps(fixture)
