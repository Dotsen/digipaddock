"""the data key and the MySQL user of kd-data on a target server (target_setup.sh, deploy_target.sh)."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from gate import agent_db_grants

ROOT = Path(__file__).resolve().parents[3]
SYSADMIN = ROOT / "agents" / "sysadmin"
TARGET = (SYSADMIN / "install/target_setup.sh").read_text(encoding="utf-8")
DEPLOY = (SYSADMIN / "install/deploy_target.sh").read_text(encoding="utf-8")
SETUP = ROOT / "common" / "install" / "data_read_setup.sh"
BASH = shutil.which("bash")


def secret_re():
    return agent_db_grants.SECRET_COLUMN


@pytest.mark.parametrize(
    "column",
    [
        "auth",  # a Web Push subscription's secret (KD-9620)
        "password",
        "account_password",
        "email_password",
        "passwd",
        "user_pwd",
        "pass",
        "smtp_pass",
        "secret",
        "secret2",
        "client_secret_hash",
        "webhook_secret",
        "token",
        "token_hash",
        "access_token",
        "cookies_json",
        "api_key",
        "apikey",
        "auth_key",
        "private_key",
        "privkey",
        "salt",
        "otp",
        "totp_secret",
        "credentials",
        "hashedValidator",
    ],
)
def test_secret_columns_are_hidden_by_name(column):
    assert secret_re().search(column)


@pytest.mark.parametrize(
    "column",
    [
        "id",
        "name",
        "brand_id",
        "status",
        "created_at",
        "passed",
        "passage",
        "webhook_url",
        "client_id",
        "partner_id",
        "host",
        "username",
        "photo",
        "author",
        "auth_method",
        "endpoint_url",  # a proxy address stays readable: the gate masks its password (the owner, 06.12.2026)
    ],
)
def test_ordinary_columns_stay_visible(column):
    assert not secret_re().search(column)


def test_the_sysadmin_line_stays_and_the_data_line_forces_the_data_mode():
    sysadmin = 'printf \'restrict,command="%s",from="%s" %s\\n\' "$GATE" "$STAGE_IP" "$ro_key" > "$tmp"'
    data = 'printf \'restrict,command="%s --data",from="%s" %s\\n\' "$GATE" "$STAGE_IP" "$data_key" >> "$tmp"'
    assert sysadmin in TARGET and data in TARGET
    assert (
        TARGET.index(sysadmin)
        < TARGET.index(data)
        < TARGET.index('mv -f "$tmp" /home/agent-ro/.ssh/authorized_keys')
    )
    # the key, the databases and the hidden columns are checked before they reach authorized_keys or SQL
    for check in (
        "[[ $data_key =~ ^ssh-ed25519\\ [A-Za-z0-9+/]+={0,2}\\ agent-data@",
        "[[ $data_dbs =~ ^[A-Za-z0-9_]+( [A-Za-z0-9_]+)*$ ]]",
        "--data-hidden: <db>.<table>.<column>",
    ):
        assert check in TARGET
    assert TARGET.index("[[ $data_dbs =~") < TARGET.index("# 1. agent-ro")


def test_agent_data_gets_columns_without_secrets_and_two_connections():
    assert "WITH MAX_USER_CONNECTIONS 2;" in TARGET
    # no grant of its own here: agent-db-grants gives the columns, as a difference (never REVOKE ALL first)
    assert "REVOKE ALL" not in TARGET and "GRANT SELECT ON \\`" not in TARGET
    assert "DATA_SECRET_RE" not in TARGET and "data_grants" not in TARGET
    # its own cnf, never the sysadmin's; no default database: kd-data names it
    assert (
        'printf \'[client]\\nuser=agent_data\\npassword="%s"\\n\' "$pw" > "$tmp"'
        in TARGET
    )
    assert (
        'mv -f "$tmp" "$DATA_CNF"' in TARGET
        and "DATA_CNF=/home/agent-ro/.my-data.cnf" in TARGET
    )
    assert "DROP USER IF EXISTS 'agent_data'@'localhost'" in TARGET


def merge_list(installed, mysql_db="", data_dbs=None, data_hidden=""):
    """Run target_setup.sh's own merge of agent-db-grants' list: the list it would install."""
    start = TARGET.index("import json, sys\npath, ro_db")
    code = TARGET[start : TARGET.index("' \\\n", start)]
    path = installed
    args = [str(path), mysql_db, "1" if data_dbs else "", data_dbs or "", data_hidden]
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(done.stdout)


def test_the_list_keeps_what_an_install_does_not_name(tmp_path):
    installed = tmp_path / "db-grants.json"
    first = merge_list(
        installed, "shop", "shop archive", "shop.customers.phone shop.x.y"
    )
    assert first == {
        "schema_version": 1,
        "users": {"agent_ro": ["shop"], "agent_data": ["shop", "archive"]},
        "hidden": ["shop.customers.phone", "shop.x.y"],
    }
    installed.write_text(json.dumps(first), encoding="utf-8")
    # an install without --mysql-db and the data key keeps both entries and the hidden columns
    assert merge_list(installed) == first
    # the data databases come with their hidden columns: given again, both are replaced
    assert merge_list(installed, data_dbs="shop")["hidden"] == []
    assert merge_list(installed, data_dbs="shop")["users"]["agent_ro"] == ["shop"]
    # the list target_setup.sh writes is one the helper loads
    installed.write_text(json.dumps(first), encoding="utf-8")
    assert agent_db_grants.load_config(str(installed))["users"]["agent_data"] == [
        "shop",
        "archive",
    ]


def test_the_grants_helper_its_list_and_its_timer_are_installed():
    assert "DB_GRANTS=/usr/local/libexec/agent-db-grants" in TARGET
    assert "DB_GRANTS_CONF=$FORBIDDEN_DIR/db-grants.json" in TARGET
    assert 'install -o root -g root -m 0755 "$db_grants_src" "$DB_GRANTS"' in TARGET
    assert 'install -o root -g root -m 0644 "$tmp" "$DB_GRANTS_CONF"' in TARGET
    # once a minute: a table a migration adds is readable within a minute
    assert "[Timer]\\nOnCalendar=minutely\\nAccuracySec=5s\\n" in TARGET
    assert "ExecStart=%s -I %s apply\\n" in TARGET
    assert "systemctl enable --now agent-db-grants.timer" in TARGET
    # the first run is the install's own, and its failure (a violation, a MySQL error) stops the install
    first = TARGET.index('"$py" -I "$DB_GRANTS" apply --verbose')
    assert "exit 1; }" in TARGET[first : first + 220]
    # the users exist before the helper grants them anything
    assert (
        TARGET.index("CREATE USER IF NOT EXISTS 'agent_ro'")
        < TARGET.index("CREATE USER IF NOT EXISTS 'agent_data'")
        < first
        < TARGET.index("# 8. The gateway's self-check")
    )
    # --check shows the timer and the read-only check; --remove takes all of it away
    assert 'say "db grants check" "$("$py" -I "$DB_GRANTS" check' in TARGET
    remove = TARGET[TARGET.index('if [ "$mode" = remove ]') :]
    assert "systemctl disable --now agent-db-grants.timer" in remove
    assert (
        'rm -f "$DB_GRANTS_UNIT.service" "$DB_GRANTS_UNIT.timer" "$DB_GRANTS" "$DB_GRANTS_CONF"'
        in remove
    )


def test_deploy_sends_the_grants_helper_and_no_table_list():
    assert "put agents/sysadmin/gate/agent_db_grants.py agent_db_grants.py" in DEPLOY
    assert "--db-grants $remote_dir/agent_db_grants.py" in DEPLOY
    assert 'mysql_args="--mysql-db $2"' in DEPLOY
    assert "mysql_tables" not in DEPLOY and "mysql_tables" not in TARGET
    assert "--mysql-tables" not in DEPLOY and "--mysql-tables" not in TARGET


def test_self_check_of_the_data_mode():
    assert 'SSH_ORIGINAL_COMMAND=uptime "$GATE" --data' in TARGET
    assert "agent_data@localhost*)" in TARGET


def test_deploy_sends_the_data_key_only_to_servers_with_databases():
    assert (
        "data_dbs=$(list_field data_databases)" in DEPLOY
        and "list_field data_hidden_columns" in DEPLOY
    )
    assert 'cat "/home/$STAGE_DATA_USER/.ssh/agent_data_ed25519.pub"' in DEPLOY
    assert "agent-data@$STAGE$ ]]" in DEPLOY
    assert '$mysql_args $data_args $read_args"' in DEPLOY
    # the data user pins the same host key as the sysadmin and the exec user, written in its own name
    assert 'if [ -n "$data_user" ]; then pin_key "$data_user"; fi' in DEPLOY
    assert "chown" not in DEPLOY.split("pin_key() {")[1].split("\nEOF")[0]
    # only when a key of that user goes to the server (the data key here, the read key of kd-server-read)
    assert '$SYSADMIN_USER $STAGE_EXEC_USER $PIN_DATA_USER"' in DEPLOY


@pytest.mark.skipif(BASH is None, reason="no bash")
@pytest.mark.parametrize(
    "script",
    [
        SYSADMIN / "install/target_setup.sh",
        SYSADMIN / "install/deploy_target.sh",
        SETUP,
    ],
)
def test_scripts_parse(script):
    assert (
        subprocess.run([BASH, "-n", str(script)], capture_output=True).returncode == 0
    )


def test_module_setup_keeps_the_key_from_agents():
    text = SETUP.read_text(encoding="utf-8")
    assert (
        'want "$KEY" "$data:$data" 600' in text
        and 'want "$HOME_DIR" "$data:$data" 700' in text
    )
    assert '! runuser -u "$user" -- test -r "$KEY"' in text
    assert 'install -d -o "$data" -g "$observe" -m 2750 "$JOURNAL"' in text
    assert 'systemctl stop "digipaddock-cap-$agent-data@*.service"' in text
