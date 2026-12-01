"""The read key of kd-server-read and the helper of `conf` on a target server (target_setup.sh, deploy_target.sh)."""

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SETUP = (ROOT / "common/install/server_read_setup.sh").read_text(encoding="utf-8")
SYSADMIN = ROOT / "agents" / "sysadmin"
TARGET = (SYSADMIN / "install/target_setup.sh").read_text(encoding="utf-8")
DEPLOY = (SYSADMIN / "install/deploy_target.sh").read_text(encoding="utf-8")
SUDOERS = '"$py" -I "$GATE" --sudoers > "$tmp"'
MOVE = 'mv -f "$tmp" /home/agent-ro/.ssh/authorized_keys'


def test_the_conf_helper_is_installed_before_sudoers_checked_and_removed():
    assert "CONF_VIEW=/usr/local/bin/agent-conf-view" in TARGET
    assert "--conf-view) conf_view_src=$2; shift 2 ;;" in TARGET
    assert '[ -n "$conf_view_src" ] || { echo "--conf-view <file> is required' in TARGET
    parsed = 'ast.parse(open(sys.argv[1], encoding="utf-8").read())\' "$conf_view_src"'
    shebang = '[ "$(head -c2 "$conf_view_src")" = \'#!\' ] || {'
    install = '{ echo "#!$py -I"; tail -n +2 "$conf_view_src"; } > "$tmp"\ninstall -o root -g root -m 0755 "$tmp" "$CONF_VIEW"'
    assert (
        TARGET.index(parsed)
        < TARGET.index(shebang)
        < TARGET.index(install)
        < TARGET.index(SUDOERS)
    )
    remove = next(
        line
        for line in TARGET.splitlines()
        if line.startswith("  rm -f /etc/sudoers.d/agent-ro ")
    )
    assert '"$CONF_VIEW"' in remove
    restorecon = next(
        line
        for line in TARGET.splitlines()
        if "restorecon -R /home/agent-ro/.ssh" in line
    )
    assert '"$CONF_VIEW"' in restorecon


def test_the_read_line_forces_the_read_mode_and_the_other_lines_stay():
    sysadmin = 'printf \'restrict,command="%s",from="%s" %s\\n\' "$GATE" "$STAGE_IP" "$ro_key" > "$tmp"'
    data = 'printf \'restrict,command="%s --data",from="%s" %s\\n\' "$GATE" "$STAGE_IP" "$data_key" >> "$tmp"'
    read = (
        'if [ -n "$read_key" ]; then printf \'restrict,command="%s --read",from="%s" %s\\n\' '
        '"$GATE" "$STAGE_IP" "$read_key" >> "$tmp"; fi'
    )
    assert (
        TARGET.index(sysadmin)
        < TARGET.index(data)
        < TARGET.index(read)
        < TARGET.index(MOVE)
    )


def test_the_read_key_is_checked_before_it_reaches_authorized_keys():
    assert "--read-key) read_key=$2; shift 2 ;;" in TARGET
    assert "READ_COMMENT=agent-read@$stage_alias" in TARGET
    check = (
        "[[ -z $read_key || ( $read_key =~ ^ssh-ed25519\\ [A-Za-z0-9+/]+={0,2}\\ agent-read@[A-Za-z0-9-]+$ "
        '&& $read_key == *" $READ_COMMENT" ) ]]'
    )
    assert check in TARGET
    assert TARGET.index(check) < TARGET.index("# 1. agent-ro")


def test_self_check_of_the_read_mode_and_of_conf():
    # the read mode: the login history is refused whether its file exists or not, an ordinary command runs
    assert (
        "SSH_ORIGINAL_COMMAND='tail -n 1 /var/log/auth.log' \"$GATE\" --read" in TARGET
    )
    assert "SSH_ORIGINAL_COMMAND='last -n 1' \"$GATE\" --read" in TARGET
    assert 'SSH_ORIGINAL_COMMAND=uptime "$GATE" --read' in TARGET
    # conf: a file only root reads, so the probe goes through the helper's sudoers line as well
    assert "probe_conf=$FORBIDDEN_DIR/probe.env" in TARGET
    assert 'SSH_ORIGINAL_COMMAND="conf $probe_conf" "$GATE"' in TARGET
    assert '"PROBE_WORD=***"*"PROBE_PORT=8080"*)' in TARGET
    assert TARGET.index('rm -f "$probe_conf"') > TARGET.index(
        'SSH_ORIGINAL_COMMAND="conf $probe_conf"'
    )
    assert TARGET.index("--- self-check") < TARGET.index('"$GATE" --read')


def test_deploy_puts_the_conf_helper_and_passes_it():
    put = "put agents/sysadmin/gate/agent_conf_view.py agent_conf_view.py"
    assert DEPLOY.index(put) < DEPLOY.index("target_setup.sh --gate")
    assert "--conf-view $remote_dir/agent_conf_view.py" in DEPLOY


def test_deploy_sends_the_read_key_to_every_server_once_the_stage_has_it():
    # asked through a command that tells "no key yet" from a failed connection: a failed ssh must not take the
    # installed line away
    ask = 'ssh "$STAGE" "f=/home/$STAGE_DATA_USER/.ssh/agent_read_ed25519.pub; if [ -f \\$f ]; then cat \\$f; else echo none; fi"'
    assert ask in DEPLOY
    assert "agent-read@$STAGE$ ]]" in DEPLOY
    assert "read_args=\"--read-key '$read_key'\"" in DEPLOY
    assert '$mysql_args $data_args $read_args"' in DEPLOY
    assert DEPLOY.index(ask) < DEPLOY.index(
        "remote_dir=$(ssh"
    )  # checked locally before anything reaches the target


def test_deploy_pins_the_host_key_for_the_data_user_when_either_of_its_keys_goes():
    assert (
        'if [ -n "$data_args$read_args" ]; then PIN_DATA_USER=$STAGE_DATA_USER; fi'
        in DEPLOY
    )
    assert '$SYSADMIN_USER $STAGE_EXEC_USER $PIN_DATA_USER"' in DEPLOY
    assert 'if [ -n "$data_user" ]; then pin_key "$data_user"; fi' in DEPLOY


def test_the_read_key_setup_parses():
    script = str(ROOT / "common/install/server_read_setup.sh")
    assert (
        subprocess.run(
            [shutil.which("bash"), "-n", script], capture_output=True
        ).returncode
        == 0
    )


def test_the_read_key_is_the_data_users_second_key_and_no_agent_reads_it():
    assert "KEY=$HOME_DIR/.ssh/agent_read_ed25519" in SETUP
    assert (
        '-C "agent-read@$stage" -f "$KEY"' in SETUP
    )  # the comment target_setup.sh checks
    assert (
        'want "$KEY" "$data:$data" 600' in SETUP
        and 'want "$HOME_DIR" "$data:$data" 700' in SETUP
    )
    assert '! runuser -u "$user" -- test -r "$KEY"' in SETUP
    assert "agent_data_ed25519" not in SETUP  # kd-data's key is data_read_setup.sh's


def test_the_read_journal_is_written_by_the_data_user_and_read_by_the_host_reader():
    assert "JOURNAL=/var/log/digipaddock-data" in SETUP
    assert 'owned file "$JOURNAL/read.jsonl" "$data" "$observe" 640' in SETUP
    assert 'want "$JOURNAL/read.jsonl" "$data:$observe" 640' in SETUP
    assert '! runuser -u "$user" -- test -w "$JOURNAL/read.jsonl"' in SETUP
    # its own rotation file: data_read_setup.sh compares the one of data.jsonl byte for byte
    assert "ROTATE_FILE=/etc/logrotate.d/digipaddock-server-read" in SETUP
    assert 'ROTATE="$JOURNAL/read.jsonl {' in SETUP and "data.jsonl" not in SETUP
    # fixed through the descriptor helper, never by path: a planted link is not followed
    for line in SETUP.splitlines():
        code = line.split("#", 1)[0]
        assert not (
            re.search(r"\b(chown|chmod|install)\b", code) and "read.jsonl" in code
        ), line
        assert not re.search(r"\[ -f \"\$JOURNAL/", code), line


def test_disabling_stops_the_agents_calls_and_keeps_the_key():
    disable = SETUP[SETUP.index("  disable)") :]
    assert 'systemctl stop "digipaddock-cap-$agent-data@*.service"' in disable
    assert "rm " not in disable and "KEY" not in disable
