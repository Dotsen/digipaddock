"""board_setup.sh: certbot's Let's Encrypt account is the owner's step, exit 3 before anything of the site (KD-9513)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTALL = REPO / "common" / "install"
POSIX = os.name == "posix" and shutil.which("bash") is not None
ACCOUNTS = "accounts/acme-v02.api.letsencrypt.org/directory"


def _text(name="board_setup.sh"):
    return (INSTALL / name).read_text(encoding="utf-8")


def _ready(le_dir, host="cabinet.example.test"):
    script = '. "$1"\nkd_le_ready "$2" "$3" || { rc=$?; kd_le_owner_step; exit $rc; }\n'
    return subprocess.run(
        [
            "bash",
            "-c",
            script,
            "_",
            str(INSTALL / "lib" / "letsencrypt.sh"),
            host,
            str(le_dir),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.skipif(not POSIX, reason="bash: Linux")
def test_a_new_host_without_an_account_is_the_owners_step(tmp_path):
    # certbot's own directories, no account in them
    (tmp_path / ACCOUNTS).mkdir(parents=True)
    proc = _ready(tmp_path)
    assert proc.returncode == 1
    assert "certbot has no Let's Encrypt account" in proc.stderr
    assert "certbot register --agree-tos -m <your e-mail>" in proc.stderr
    assert _ready(tmp_path / "missing").returncode == 1  # no /etc/letsencrypt at all


@pytest.mark.skipif(not POSIX, reason="bash: Linux")
def test_a_registered_account_lets_certbot_ask(tmp_path):
    account = tmp_path / ACCOUNTS / "0123abcd"
    account.mkdir(parents=True)
    (account / "regr.json").write_text("{}", encoding="utf-8")
    proc = _ready(tmp_path)
    assert proc.returncode == 0 and proc.stderr == ""


@pytest.mark.skipif(not POSIX, reason="bash: Linux")
def test_another_servers_account_is_not_the_one_certonly_uses(tmp_path):
    staging = (
        tmp_path / "accounts/acme-staging-v02.api.letsencrypt.org/directory/0123abcd"
    )
    staging.mkdir(parents=True)
    (staging / "regr.json").write_text("{}", encoding="utf-8")
    assert _ready(tmp_path).returncode == 1


@pytest.mark.skipif(not POSIX, reason="bash: Linux")
def test_a_host_with_its_certificate_needs_nothing(tmp_path):
    live = tmp_path / "live" / "cabinet.example.test"
    live.mkdir(parents=True)
    (live / "fullchain.pem").write_text("cert", encoding="utf-8")
    assert _ready(tmp_path).returncode == 0
    assert _ready(tmp_path, host="other.example.test").returncode == 1


def test_board_setup_stops_with_3_before_the_site_and_certbot():
    text = _text()
    assert '. "$REPO/common/install/lib/letsencrypt.sh"' in text
    stop = 'kd_le_ready "$HOST" || { kd_le_owner_step; exit 3; }'
    assert text.count(stop) == 2  # the account mode and the install
    install = text.index(stop, text.index("kd_factory_host || exit 1"))
    assert install < text.index("install -d -o root -g root -m 0755 /var/www/$HOST")
    assert install < text.index("nginx -t") < text.index("certbot certonly")
    # the account mode only checks: it exits before the factory host's check and anything of the site
    mode = text.index('if [ "$mode" = account ]; then')
    assert mode < text.index("kd_factory_host || exit 1")
    assert text.index("exit 0", mode) < text.index("kd_factory_host || exit 1")
    # never registers for the owner
    assert "--agree-tos" not in text and "certbot register" not in text
    lib = _text("lib/letsencrypt.sh")
    # said, never run
    assert lib.count("certbot register") == 1
    assert 'echo "  $KD_LE_REGISTER" >&2' in lib


def test_board_setup_refuses_an_unknown_mode():
    assert (
        'case $mode in install|account) ;; *) echo "usage: board_setup.sh [account]" >&2; exit 2 ;; esac'
        in _text()
    )
