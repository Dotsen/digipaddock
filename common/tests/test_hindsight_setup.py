"""hindsight_setup.sh: the agents' memory server; an installed one stays as it is."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "common" / "install" / "hindsight_setup.sh"
HS = REPO / "common" / "hindsight"
BASH = next((c for c in (r"C:\Program Files\Git\bin\bash.exe", shutil.which("bash")) if c and Path(c).exists()), None)


RESTART_HINDSIGHT = ('[ "$env_added" = 0 ] && [ "$pg_changed" = 0 ] && [ "$venv_changed" = 0 ] '
                     '|| systemctl restart hindsight-api.service hindsight-worker.service')


def _text():
    return SCRIPT.read_text(encoding="utf-8")


def _function(name):
    return _text().split(f"\n{name}() {{\n", 1)[1].split("\n}\n", 1)[0]


def _definition(name):
    """A function's whole definition, a one-line one too."""
    one = re.search(rf"^{name}\(\) \{{ .*\}}$", _text(), re.M)
    return one.group(0) if one else f"{name}() {{\n{_function(name)}\n}}"


def _mode(mode):
    cases = _text()[_text().rindex("\ncase $mode in"):]
    return re.search(rf"^  {mode}\)(.*?);;", cases, re.M | re.S).group(1)


@pytest.mark.skipif(BASH is None, reason="no bash")
@pytest.mark.parametrize("args", [[], ["upgrade"], ["install", "x"], ["check", "--hindsight"]])
def test_usage(args):
    proc = subprocess.run([BASH, SCRIPT.as_posix(), *args], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 2 and "usage: hindsight_setup.sh install|check|disable" in proc.stderr


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_the_whole_script_parses():
    proc = subprocess.run([BASH, "-n", SCRIPT.as_posix()], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr


def test_usage_and_root_only():
    text = _text()
    root = text.index('[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }')
    assert root < text.index('. "$TREE/common/install/lib/naming.sh"') < text.rindex("\ncase $mode in")


def test_install_keeps_an_existing_server():
    install = _function("install_all")
    # the password, the tenant key and the venv are made once: a server that has them keeps them (a venv of a lock:
    # until the lock changes, test_a_new_lock_builds_a_new_venv_and_keeps_the_old)
    assert '[ -x "$VENV/bin/hindsight-api" ] || make_venv "$OPT/venv-$api"' in _function("ensure_venv")
    assert install.index("ensure_venv") < install.index("warm_models")
    assert '[ -f "$ENV" ] || write_env' in install
    # its one restart is for new env or role settings (test_install_restarts_nothing_on_an_installed_server)
    install = install.replace(RESTART_HINDSIGHT, "")
    for act in ("openssl rand", "python3 -m venv", "CREATE ROLE", "CREATE DATABASE", "systemctl restart"):
        assert act not in install, act
    assert "python3 -m venv" in _function("make_venv") and "openssl rand" in _function("write_env")
    db = _function("server_db")
    for act in ("CREATE ROLE", "CREATE DATABASE"):
        assert act in db, act
    # the cluster is written only when the config differs (the runs below: KD-9521)
    assert _function("own_cluster_conf").startswith("  same_conf && return 0\n")
    # settings, not bytes: a header comment of an older tree restarts nothing
    assert "grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$'" in _function("settings_of")
    # the role is there before the env sets its password
    assert install.index("server_db") < install.index('[ -f "$ENV" ] || write_env')


def test_a_server_older_than_the_locale_restarts_before_the_database():
    """A server started before locale-gen — this run's or an earlier failed one's — does not
    see the locale: CREATE DATABASE with en_US.UTF-8 failed («invalid LC_COLLATE locale name»). Only a database
    still to be made restarts it: a live server whose locales an OS update regenerated keeps running."""
    db = _function("server_db")
    block = db[db.index("pg_database where datname = 'hindsight'"):db.index("CREATE DATABASE")]
    assert "if locale_newer_than_server; then" in block
    assert 'systemctl restart "postgresql@$pg-main.service"' in block  # on its own cluster only (the runs below)
    newer = _function("locale_newer_than_server")
    assert "pg_postmaster_start_time()" in newer and "/usr/lib/locale/locale-archive" in newer
    assert 'stat -c %Y' in newer


def test_install_finishes_a_server_left_half_made():
    """A model download that failed left the venv and env in place; the next install
    warms the models and repairs PostgreSQL's side again — only the password, the key and the venv are kept."""
    install = _function("install_all")
    assert "fresh_server" not in _text()
    assert install.index("server_db") < install.index("warm_models") < install.index("systemctl enable --now")
    warm = _function("warm_models")
    # models in the cache load offline; only a missing one goes to the network
    assert warm.index("HF_HUB_OFFLINE=1") < warm.index("HF_HUB_OFFLINE=0")
    assert '>/dev/null 2>&1 \\\n    || runuser -u "$base" -- env HOME="$home" HF_HUB_OFFLINE=0' in warm


def test_install_restarts_nothing_on_an_installed_server():
    install = _function("install_all")
    assert "systemctl enable --now hindsight-api.service hindsight-worker.service hindsight-backup.timer" in install
    assert "daemon-reload" in install
    # the one restart: an env that just got the example's new settings (a running server reads it at start) or
    # PostgreSQL settings just changed (the pools' connections take the role's at connect)
    restarts = [line.strip() for line in install.splitlines() if "restart" in line and not line.strip().startswith("#")]
    assert restarts == [RESTART_HINDSIGHT]
    assert install.index("add_env_settings && env_added=1") < install.index("systemctl enable --now")
    assert install.index('[ -f "$ENV" ] || write_env') < install.index("add_env_settings")
    # units and the backup script are written only when they differ
    assert 'kd_rendered_same "$1" "$2" || kd_install_rendered "$1" "$2" 0644' in _function("put_rendered")
    assert 'cmp -s "$1" "$2" || install -o root -g root -m "$3" "$1" "$2"' in _function("put_plain")


def test_versions_come_from_the_catalog():
    text = _text()
    assert "1.1.0" not in text and "2.14.1" not in text
    assert not re.search(r"postgresql@1[0-9]|/postgresql/1[0-9]/", text)
    for key in ("postgresql", "hindsight_api", "torch"):
        assert f"version {key})" in text, key
    venv = _function("venv_packages")
    assert '"torch==$torch"' in venv and '"hindsight-api==$api"' in venv
    assert '--index-url "$TORCH_INDEX" \\\n    --extra-index-url https://pypi.org/simple' in venv and "TORCH_INDEX=https://download.pytorch.org/whl/cpu\n" in text


def test_env_is_written_0600_atomically():
    env = _function("write_env")
    assert "umask 077" in env
    assert env.index('chown root:root "$tmp"') < env.index('chmod 0600 "$tmp"') < env.index('mv -f "$tmp" "$ENV"')
    assert re.search(r'> "\$ENV"', _text()) is None  # never written in place
    assert 's|@db_password@|' in env and 's|@tenant_key@|' in env


def _env_run(tmp_path, env_text, call):
    """missing_env_lines/add_env_settings of the script over a temporary env and the repository's example."""
    env = tmp_path / "coding-agent.env"
    env.write_bytes(env_text.encode())
    script = "\n".join([
        "set -euo pipefail",
        f"ENV='{env.as_posix()}'", f"HS='{HS.as_posix()}'",
        "chown() { :; }",  # not root here
        "missing_env_lines() {", _function("missing_env_lines"), "}",
        "add_env_settings() {", _function("add_env_settings"), "}",
        call,
    ])
    proc = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    return proc, env


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_an_older_env_gets_the_new_settings_and_keeps_its_own(tmp_path):
    """An env written by an older tree lacks a setting added since; install appends it — never a secret's line, never
    over a value the host already has."""
    old = ("HINDSIGHT_API_DATABASE_URL=postgresql://hindsight:s3cret@127.0.0.1:5432/hindsight\n"
           "HINDSIGHT_API_TENANT_API_KEY=k3y\n"
           "HINDSIGHT_API_LLM_MAX_CONCURRENT=4\n"
           "HINDSIGHT_API_REFLECT_WALL_TIMEOUT=1200")  # the host's own value, and no newline at the end
    proc, env = _env_run(tmp_path, old, "add_env_settings")
    assert proc.returncode == 0, proc.stderr
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines[:4] == old.splitlines()  # untouched, the missing last newline added
    added = lines[4:]
    assert "HINDSIGHT_API_AUDIT_LOG_ENABLED=true" in added and "HINDSIGHT_API_LLM_TRACE_RETENTION_DAYS=8" in added
    assert "HINDSIGHT_API_LLM_MAX_CONCURRENT=2" not in added and not any("REFLECT_WALL" in line for line in added)
    assert not any("@" in line or line.startswith("#") for line in added)
    assert "added" in proc.stdout and "HINDSIGHT_API_AUDIT_LOG_ENABLED" in proc.stdout and "k3y" not in proc.stdout
    # a second run has nothing to add: no restart
    again, _ = _env_run(tmp_path, env.read_text(encoding="utf-8"), "add_env_settings || echo nothing")
    assert again.returncode == 0 and again.stdout.strip() == "nothing"


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_current_env_lacks_nothing(tmp_path):
    example = (HS / "coding-agent.env.example").read_text(encoding="utf-8")
    current = example.replace("@db_password@", "p").replace("@tenant_key@", "k")
    proc, _ = _env_run(tmp_path, current, "missing_env_lines")
    assert proc.returncode == 0 and proc.stdout == ""


def test_check_names_the_missing_settings():
    check = _function("check")
    assert "missing_env_lines" in check and "hindsight_setup.sh install adds them" in check


def test_added_settings_are_written_like_the_env():
    add = _function("add_env_settings")
    assert "umask 077" in add
    assert add.index('chown root:root "$tmp"') < add.index('chmod 0600 "$tmp"') < add.index('mv -f "$tmp" "$ENV"')


def test_the_password_never_rides_argv():
    text = _text()
    for line in text.splitlines():
        if "PASSWORD" in line:
            assert re.search(r"printf .*PASSWORD.*\| *psql_root", line), line


def _role_settings():
    return re.search(r"^ROLE_SETTINGS=\(([^)]*)\)", _text(), re.M).group(1).split()


def test_role_settings_as_on_the_live_server():
    """KD-9521: what reaches only Hindsight's connections is its role's — the cluster's config keeps only what a role
    cannot carry (the connection limit, the shared memory) and the zone its own cluster logs in."""
    assert _role_settings() == ["hnsw.ef_search=200", "hnsw.iterative_scan=strict_order", "hnsw.max_scan_tuples=4000",
                                "statement_timeout=600s", "pg_trgm.similarity_threshold=0.15", "timezone=UTC",
                                "work_mem=8MB", "maintenance_work_mem=256MB", "effective_cache_size=1GB",
                                "log_min_duration_statement=2000"]
    conf = (HS / "postgresql-hindsight.conf").read_text(encoding="utf-8")
    names = [line.split("=")[0].strip() for line in conf.splitlines() if line.strip() and not line.startswith("#")]
    assert names == ["max_connections", "shared_buffers", "timezone", "log_timezone"]
    assert "ALTER ROLE hindsight SET ${setting%%=*} = '${setting#*=}'" in _function("set_role_settings")
    fresh = _function("server_db")
    assert "CREATE EXTENSION IF NOT EXISTS vector" in fresh and "CREATE EXTENSION IF NOT EXISTS pg_trgm" in fresh
    assert fresh.rstrip().endswith("set_role_settings")


# server_db and check_cluster of the script over fake runuser/psql/systemctl/install: a cluster described by the
# variables below, every call written to a log
CLUSTER_FUNCTIONS = ("settings_of", "same_conf", "conf_value", "foreign_databases", "shared_cluster_report",
                     "say_report", "role_settings_missing", "set_role_settings", "reload_cluster", "own_cluster_conf",
                     "check_cluster", "server_db")
FAKES = r'''
runuser() { shift 3; "$@"; }
psql() {
  local sql=""
  while [ $# -gt 0 ]; do case $1 in -c) sql+="$2;"; shift 2 ;; *) shift ;; esac; done
  sql=$(tr -s '[:space:]' ' ' <<< "$sql")
  echo "psql $sql" >> "$LOG"
  case $sql in
    *"datname not in"*) [ "$DOWN" = 0 ] || return 2; echo "$FOREIGN" ;;
    *"pg_database where datname = 'hindsight'"*) echo "$DB" ;;
    *"pg_roles where rolname = 'hindsight'"*) echo 1 ;;
    *"current_setting('max_connections')"*) echo "$MAXCONN" ;;
    *"pg_size_bytes"*) echo "$BUFFERS_OK" ;;
    *"show shared_buffers"*) echo 128MB ;;
    *"pg_conf_load_time"*) grep -c 'systemctl reload' "$LOG" || true ;;
    *"pending_restart"*) echo "$PENDING" ;;
    *"pg_db_role_setting"*) echo "$ROLE" ;;
  esac
}
systemctl() { echo "systemctl $*" >> "$LOG"; }
install() { echo "install $*" >> "$LOG"; cp "${@: -2:1}" "${@: -1}"; }
locale() { echo en_US.utf8; }
sleep() { :; }
locale_newer_than_server() { [ "$LOCALE_NEWER" = 1 ]; }
'''
ALL_ROLE = ("hnsw.ef_search=200 hnsw.iterative_scan=strict_order hnsw.max_scan_tuples=4000 statement_timeout=600s "
            "pg_trgm.similarity_threshold=0.15 TimeZone=UTC work_mem=8MB maintenance_work_mem=256MB "
            "effective_cache_size=1GB log_min_duration_statement=2000")


def _cluster_run(tmp_path, call, conf=None, **cluster):
    state = {"FOREIGN": "", "DOWN": "0", "DB": "1", "MAXCONN": "220", "BUFFERS_OK": "t", "PENDING": "0",
             "ROLE": ALL_ROLE, "LOCALE_NEWER": "0", **cluster}
    log, conf_path = tmp_path / "log", tmp_path / "hindsight.conf"
    log.write_text("", encoding="utf-8")
    if conf is not None:
        conf_path.write_text(conf, encoding="utf-8")
    functions = [f"{name}() {{\n{_function(name)}\n}}" for name in CLUSTER_FUNCTIONS]
    script = "\n".join([
        "set -euo pipefail", f"HS='{HS.as_posix()}'", f"CONF='{conf_path.as_posix()}'", f"LOG='{log.as_posix()}'",
        "pg=18", *(f"{k}='{v}'" for k, v in state.items()),
        'psql_root() { runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 "$@"; }',
        'ask() { runuser -u postgres -- psql -X -Atq "$@" 2>/dev/null || true; }',
        f"ROLE_SETTINGS=({' '.join(_role_settings())})", "pg_changed=0", "problems=()",
        FAKES, *functions, call,
    ])
    proc = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    calls = log.read_text(encoding="utf-8").splitlines()
    return proc, calls, conf_path


def _cluster_calls(calls):
    return [c for c in calls if c.startswith(("systemctl", "install"))]


OLD_CONF = ("max_connections = 220\nshared_buffers = 256MB\neffective_cache_size = 1GB\nmaintenance_work_mem = 256MB\n"
            "work_mem = 8MB\ntimezone = 'UTC'\nlog_timezone = 'UTC'\nlog_min_duration_statement = 2000\n")


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_shared_cluster_is_neither_written_nor_restarted(tmp_path):
    """KD-9521: a cluster with another service's database keeps its config and its connections; Hindsight's own
    settings go to its role."""
    proc, calls, conf = _cluster_run(tmp_path, 'server_db; echo "pg_changed=$pg_changed"', conf=OLD_CONF,
                                     FOREIGN="gitea", ROLE="hnsw.ef_search=200")
    assert proc.returncode == 0, proc.stderr
    assert _cluster_calls(calls) == []  # no conf.d file, no reload, no restart
    assert conf.read_text(encoding="utf-8") == OLD_CONF
    assert "holds other databases (gitea)" in proc.stdout and "pg_changed=1" in proc.stdout
    # the older install's file: said, never touched — every line but the two the cluster needs
    assert ("warning — " + f"{conf} of an earlier install sets effective_cache_size maintenance_work_mem work_mem "
            "timezone log_timezone log_min_duration_statement for every database") in proc.stderr
    altered = [c for c in calls if "ALTER ROLE" in c]
    assert len(altered) == 1
    for setting in _role_settings()[1:]:
        name, value = setting.split("=", 1)
        assert f"ALTER ROLE hindsight SET {name} = '{value}'" in altered[0], setting
    assert "hnsw.ef_search" not in altered[0]  # the role has it


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_shared_cluster_short_of_connections_is_the_owners_step(tmp_path):
    proc, calls, conf = _cluster_run(tmp_path, "server_db", FOREIGN="gitea zabbix", MAXCONN="100", BUFFERS_OK="f")
    assert proc.returncode == 3
    assert _cluster_calls(calls) == [] and not conf.exists()
    assert "owner's step — max_connections is 100, Hindsight needs at least 220" in proc.stderr
    assert "restart postgresql@18-main.service when its other databases allow it" in proc.stderr
    assert "warning — shared_buffers is 128MB, 256MB is advised" in proc.stderr
    assert not any("CREATE" in c or "ALTER" in c for c in calls)  # stopped before anything of its own


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_shared_cluster_that_cannot_see_the_locale_is_the_owners_step(tmp_path):
    proc, calls, _ = _cluster_run(tmp_path, "server_db", FOREIGN="gitea", DB="", LOCALE_NEWER="1")
    assert proc.returncode == 3 and _cluster_calls(calls) == []
    assert "owner's step — the server of the shared cluster started before the locale" in proc.stderr
    assert not any("CREATE DATABASE" in c for c in calls)
    # its own cluster restarts for it, then makes the database
    proc, calls, _ = _cluster_run(tmp_path, "server_db", conf=(HS / "postgresql-hindsight.conf").read_text(),
                                  DB="", LOCALE_NEWER="1")
    assert proc.returncode == 0, proc.stderr
    assert _cluster_calls(calls) == ["systemctl restart postgresql@18-main.service"]
    assert any("CREATE DATABASE hindsight" in c for c in calls)


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_its_own_cluster_is_reloaded_and_restarted_only_when_a_setting_needs_it(tmp_path):
    code = (HS / "postgresql-hindsight.conf").read_text(encoding="utf-8")
    # an older install's file: written, reloaded, no restart (max_connections and shared_buffers unchanged)
    proc, calls, conf = _cluster_run(tmp_path, 'server_db; echo "pg_changed=$pg_changed"', conf=OLD_CONF)
    assert proc.returncode == 0, proc.stderr
    cluster = _cluster_calls(calls)
    assert cluster[0].startswith("install -o root -g root -m 0644") and cluster[0].endswith(str(conf))
    assert cluster[1:] == ["systemctl reload postgresql@18-main.service"]
    assert conf.read_text(encoding="utf-8") == code and "pg_changed=1" in proc.stdout
    # a fresh cluster: the limit of connections needs a restart
    (tmp_path / "hindsight.conf").unlink()
    proc, calls, _ = _cluster_run(tmp_path, "server_db", PENDING="2")
    assert proc.returncode == 0, proc.stderr
    assert _cluster_calls(calls)[1:] == ["systemctl reload postgresql@18-main.service",
                                         "systemctl restart postgresql@18-main.service"]
    # installed: nothing written, nothing reloaded, nothing changed
    proc, calls, _ = _cluster_run(tmp_path, 'server_db; echo "pg_changed=$pg_changed"', conf=code)
    assert proc.returncode == 0, proc.stderr
    assert _cluster_calls(calls) == [] and "pg_changed=0" in proc.stdout
    assert not any("ALTER ROLE" in c for c in calls)  # the stored TimeZone=UTC is the role's timezone=UTC


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_cluster_that_does_not_answer_stops_the_install(tmp_path):
    proc, calls, _ = _cluster_run(tmp_path, "server_db", DOWN="1")
    assert proc.returncode == 1 and "PostgreSQL 18 does not answer" in proc.stderr
    assert _cluster_calls(calls) == []


def _check_cluster(tmp_path, **kw):
    proc, calls, _ = _cluster_run(tmp_path, 'check_cluster; printf "problem: %s\\n" "${problems[@]}"', **kw)
    assert proc.returncode == 0, proc.stderr
    assert _cluster_calls(calls) == []  # check changes nothing
    return [line[len("problem: "):] for line in proc.stdout.splitlines() if line.startswith("problem: ") and line[9:]]


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_check_reports_the_cluster_as_install_sees_it(tmp_path):
    code = (HS / "postgresql-hindsight.conf").read_text(encoding="utf-8")
    assert _check_cluster(tmp_path, conf=code) == []
    # its own cluster: the file
    assert [p for p in _check_cluster(tmp_path, conf=OLD_CONF) if "settings differ from" in p]
    # a shared one: the file is not its business, the limit of connections is
    assert _check_cluster(tmp_path, conf=OLD_CONF, FOREIGN="gitea") == []
    problems = _check_cluster(tmp_path, conf=OLD_CONF, FOREIGN="gitea", MAXCONN="100")
    assert len(problems) == 1 and problems[0].startswith("max_connections is 100, Hindsight needs at least 220")
    assert problems[0].endswith("(a shared cluster: the owner's step)")
    # a role without its settings
    problems = _check_cluster(tmp_path, conf=code, ROLE="hnsw.ef_search=200")
    assert problems == ["the role hindsight lacks hnsw.iterative_scan=strict_order hnsw.max_scan_tuples=4000 "
                        "statement_timeout=600s pg_trgm.similarity_threshold=0.15 timezone=UTC work_mem=8MB "
                        "maintenance_work_mem=256MB effective_cache_size=1GB log_min_duration_statement=2000 — "
                        "hindsight_setup.sh install sets them"]
    assert _check_cluster(tmp_path, DOWN="1")[0] == "PostgreSQL 18 does not answer — systemctl status postgresql@18-main.service"


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_check_warns_of_an_older_file_on_a_shared_cluster(tmp_path):
    proc, _, conf = _cluster_run(tmp_path, 'check_cluster; say_report "$warnings"', conf=OLD_CONF, FOREIGN="gitea")
    assert proc.returncode == 0, proc.stderr
    assert f"warning — {conf} of an earlier install sets effective_cache_size" in proc.stderr
    assert "the owner may remove those lines and reload postgresql@18-main.service" in proc.stderr


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_the_shared_clusters_warning_is_said_once_a_pass(tmp_path):
    """KD-9528: a pass said «shared_buffers is 128MB, 256MB is advised» up to three times — the check before the
    install, the install, the check after it. check_cluster keeps the warnings; check says them only when it
    passes and the install did not say them already; server_db says them and marks it."""
    proc, _, _ = _cluster_run(tmp_path, 'check_cluster; printf "kept: %s\\n" "$warnings"', FOREIGN="gitea",
                              BUFFERS_OK="f")
    assert proc.returncode == 0, proc.stderr
    assert "warning" not in proc.stderr  # kept, not said
    assert "kept: warn: shared_buffers is 128MB, 256MB is advised" in proc.stdout
    proc, _, _ = _cluster_run(tmp_path, 'server_db; echo "warned=$warned"', FOREIGN="gitea", BUFFERS_OK="f")
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr.count("warning — shared_buffers is 128MB") == 1 and "warned=1" in proc.stdout
    check = _function("check")
    say = '[ "$warned" = 1 ] || say_report "$warnings" || true'
    assert check.index('printf \'hindsight: %s\\n\' "${problems[@]}" >&2') < check.index(say)
    assert check.index(say) < check.index('echo "hindsight: ok')
    db = _function("server_db")
    assert db.index("warned=1") < db.index('say_report "$(shared_cluster_report)" || exit 3')
    assert "\nwarned=0" in _text() and '\nwarnings=""' in _text()


def test_example_env_has_no_placeholder_but_secrets():
    body = [line for line in (HS / "coding-agent.env.example").read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")]
    assert set(re.findall(r"@[a-z_]+@", "\n".join(body))) == {"@db_password@", "@tenant_key@"}
    assert not any("<" in line for line in body)
    assert "HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2" in body
    assert "HINDSIGHT_API_RERANKER_LOCAL_MODEL=cross-encoder/mmarco-mMiniLMv2-L12-H384-v1" in body


def test_units_are_rendered_and_the_backup_installed():
    """10.8 of the rename review: hindsight-backup.timer (its zone is the host's) reaches the host rendered;
    So does the backup service (its directory is the host's)."""
    text = _text()
    assert re.search(r"for unit in hindsight-api\.service hindsight-worker\.service hindsight-backup\.timer; do\n"
                     r'\s+put_rendered "\$HS/\$unit" "\$UNITS/\$unit"', text)
    assert 'put_rendered "$HS/hindsight-backup.service" "$UNITS/hindsight-backup.service"' in text
    assert 'kd_rendered_same "$HS/hindsight-backup.service" "$UNITS/hindsight-backup.service"' in text
    assert 'put_plain "$HS/hindsight-backup.sh" "$BACKUP" 0755' in text
    assert "@host:timezone@" in (HS / "hindsight-backup.timer").read_text(encoding="utf-8")
    render = (REPO / "common" / "install" / "render_host.sh").read_text(encoding="utf-8")
    present = re.search(r'^PRESENT="([^"]*)"', render, re.M).group(1).split()
    for unit in ("hindsight-api.service", "hindsight-worker.service", "hindsight-backup.timer",
                 "hindsight-backup.service"):
        assert f"common/hindsight/{unit}" in present, unit  # every release re-renders them


def test_the_dumps_go_to_the_hosts_backup_dir():
    """No deployment's path in the code — host.json's backup_dir (default /var/backups/digipaddock)."""
    service = (HS / "hindsight-backup.service").read_text(encoding="utf-8")
    assert "Environment=HINDSIGHT_DUMPS=@host:backup_dir@/hindsight" in service
    backup = (HS / "hindsight-backup.sh").read_text(encoding="utf-8")
    assert 'dir=${HINDSIGHT_DUMPS:?' in backup
    assert 'DUMPS=$(/usr/bin/python3 -I "$TREE/common/kd/naming.py" host backup_dir)/hindsight' in _text()
    assert '[ -d "$DUMPS" ] || problems+=' in _function("check")
    for path in (*HS.iterdir(), SCRIPT):
        assert "/backups/stage" not in path.read_text(encoding="utf-8"), path.name


def test_the_llm_units_read_the_hosts_claude_token():
    """Hindsight's Claude calls authenticate with the host's token (systemd reads it as root; the SDK passes
    the unit's environment to claude) — without the file, the base user's stored login as before."""
    for unit in ("hindsight-api.service", "hindsight-worker.service"):
        lines = (HS / unit).read_text(encoding="utf-8").splitlines()
        assert "EnvironmentFile=-/etc/digipaddock/claude.env" in lines, unit
        assert lines.index("EnvironmentFile=-/etc/digipaddock/claude.env") > lines.index(
            "EnvironmentFile=/etc/hindsight/coding-agent.env"), unit


def test_units_wait_for_any_postgresql_cluster():
    """postgresql.service, not one cluster's unit — every cluster unit is Before= it, and the major
    version of the catalog changes without the units."""
    for unit in ("hindsight-api.service", "hindsight-worker.service", "hindsight-backup.service"):
        text = (HS / unit).read_text(encoding="utf-8")
        assert "After=" in text and "postgresql.service" in text and "postgresql@" not in text, unit


def test_check_covers_the_server():
    check = _function("check")
    for piece in ('prereq.sh" check --hindsight', "check_cluster", "pg_roles", "pg_database", "pg_extension", "pg_trgm vector",
                  "importlib.metadata", '"$api"', "HINDSIGHT_API_TENANT_API_KEY", "HINDSIGHT_API_DATABASE_URL",
                  "root:root 600", "@db_password@\\|@tenant_key@", "systemctl is-enabled", "systemctl is-active",
                  'curl -fs -m 10 -o /dev/null "$HEALTH"'):
        assert piece in check, piece
    assert "\nHEALTH=http://127.0.0.1:9077/health\n" in _text() and "exit 1" in check


def _files_run(tmp_path, call):
    script = "\n".join([
        "set -euo pipefail", f"VENV='{(tmp_path / 'venv').as_posix()}'", f"ENV='{(tmp_path / 'env').as_posix()}'",
        f"UNITS='{tmp_path.as_posix()}'", "problems=()",
        *(f"{name}() {{\n{_function(name)}\n}}" for name in ("not_installed", "want_file")), call,
    ])
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_first_installs_check_is_one_line(tmp_path):
    """KD-9528: before its first install the check printed some twenty «problems» — a unit «differs from the code»
    that is not there, no role, no database — the list of what the install was about to make. Nothing of Hindsight's
    own on the host is one line; a missing file is «not installed», a present one that differs «differs»."""
    check = _function("check")
    first = 'if not_installed; then\n    echo "hindsight: not installed yet — hindsight_setup.sh install makes it" >&2'
    assert check.startswith("  # a first install") and first in check
    assert check.index(first) < check.index("prereq.sh") < check.index("check_cluster")
    assert _files_run(tmp_path, "not_installed").returncode == 0
    for made in ("venv", "env", "hindsight-api.service"):
        (tmp_path / made).write_text("", encoding="utf-8")
        assert _files_run(tmp_path, "not_installed").returncode == 1, made
        (tmp_path / made).unlink()
    (tmp_path / "same").write_text("a", encoding="utf-8")
    (tmp_path / "other").write_text("b", encoding="utf-8")
    call = ('want_file "$UNITS/none" cmp -s "$UNITS/same" "$UNITS/none"; want_file "$UNITS/other" cmp -s "$UNITS/same" '
            '"$UNITS/other"; want_file "$UNITS/same" cmp -s "$UNITS/same" "$UNITS/same"; printf "%s\\n" "${problems[@]}"')
    proc = _files_run(tmp_path, call)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [f"{tmp_path.as_posix()}/none: not installed",
                                        f"{tmp_path.as_posix()}/other: differs from the code"]
    # every installed file of check says which
    assert "differs from the code\")" not in check
    for path in ('"$UNITS/$unit"', '"$UNITS/hindsight-backup.service"', '"$BACKUP"', '"$TMPFILES"'):
        assert f"want_file {path}" in check, path


def test_waiting_for_the_server_prints_no_failed_attempt():
    """KD-9519: the first start takes minutes — curl's `(7) Failed to connect` per attempt read as a failure.
    Neither the wait nor the check prints curl's own error: the check's one problem line says why."""
    install = _function("install_all")
    assert 'curl -fs -m 5 -o /dev/null "$HEALTH" && break' in install
    assert "curl -fsS" not in _text()
    assert 'problems+=("hindsight-api does not answer on $HEALTH — journalctl -u hindsight-api")' in _function("check")


def test_check_says_when_the_venv_is_not_roots_alone():
    """The API and the worker run claude_agent_sdk's bundled claude from the venv with the host's token: check
    names an entry of the venv another user owns or may write."""
    check = _function("check")
    assert "venv_unsafe" in check and "bundled claude" in check


def _unsafe(tmp_path, owner):
    """venv_unsafe of the script over a venv in ``tmp_path``, its owner the test's user in place of root."""
    opt = tmp_path / "opt"
    real = opt / "venv-1.1.0" / "lib" / "claude_agent_sdk" / "_bundled"
    real.mkdir(parents=True)
    (real / "claude").write_bytes(b"\x7fELF")
    for path in (opt, *opt.rglob("*")):
        path.chmod(0o755)
    (opt / "venv").symlink_to(opt / "venv-1.1.0")
    body = _function("venv_unsafe").replace("-user root", f"-user {owner}")
    script = "\n".join(["set -euo pipefail", f"OPT='{opt}'", f"VENV='{opt / 'venv'}'",
                        "venv_unsafe() {", body, "}", "venv_unsafe"])
    return opt, lambda: subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(BASH is None or not hasattr(os, "geteuid"), reason="owners and modes: Linux")
def test_a_venv_entry_others_may_write_is_named(tmp_path):
    import pwd

    opt, run = _unsafe(tmp_path, pwd.getpwuid(os.geteuid()).pw_name)
    proc = run()
    assert proc.returncode == 0 and proc.stdout == "", proc.stderr  # all the owner's, nothing writable by others
    claude = opt / "venv-1.1.0" / "lib" / "claude_agent_sdk" / "_bundled" / "claude"
    claude.chmod(0o775)
    assert run().stdout.strip() == str(claude)
    claude.chmod(0o755)
    (opt / "venv-1.1.0").chmod(0o757)
    assert run().stdout.strip() == str(opt / "venv-1.1.0")
    (opt / "venv-1.1.0").chmod(0o755)
    (opt / "venv").unlink()
    (opt / "venv").symlink_to(tmp_path)
    assert "not a venv of" in run().stdout


@pytest.mark.skipif(BASH is None or not hasattr(os, "geteuid"), reason="owners and modes: Linux")
def test_a_venv_of_another_owner_is_named(tmp_path):
    opt, run = _unsafe(tmp_path, "root" if os.geteuid() != 0 else "nobody")
    assert run().stdout.strip() == str(opt)  # the first entry not of the expected owner


def test_disable_keeps_the_data():
    disable = _mode("disable")
    assert "systemctl disable --now hindsight-api.service hindsight-worker.service hindsight-backup.timer" in disable
    for banned in ("DROP", "rm ", "dropdb", "userdel"):
        assert banned not in disable, banned


def test_install_ends_with_the_check_and_the_clients_hint():
    install = _mode("install")
    assert install.index("install_all") < install.index("check")
    assert "stage_setup.sh" in _function("install_all")  # the agents' clients come with the next stage_setup.sh


TMPFILES = HS / "hindsight-plugin.tmpfiles.conf"


def _folders():
    return [line.split() for line in TMPFILES.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def test_the_plugins_shared_folders_are_roots_and_open_to_every_agent():
    """The plugin's session cache and its engine's lease live in the shared temp folder at paths without the user:
    the first agent to start after a boot made them its own and the others' plugins ran no engine (KD-9518)."""
    folders = {path: (kind, mode, owner, group, age) for kind, path, mode, owner, group, age in _folders()}
    assert list(folders) == ["/tmp/hindsight-claude-code", "/tmp/hindsight-coding-agent",
                             "/tmp/hindsight-coding-agent/deepen"]  # a parent before its child
    assert all(kind == "d" and (owner, group) == ("root", "root") for kind, _, owner, group, _ in folders.values())
    # written by every agent, sticky: an agent removes and renames only its own entries
    for path in ("/tmp/hindsight-claude-code", "/tmp/hindsight-coding-agent/deepen"):
        assert folders[path][1] == "1777", path
        # a folder with its own line is skipped by the cleaning of /tmp: the age is set here
        assert re.fullmatch(r"\d+d", folders[path][4]), path
    assert folders["/tmp/hindsight-coding-agent"][1] == "0755"


def test_install_makes_the_shared_folders_and_check_names_one_that_is_off():
    text, install, check = _text(), _function("install_all"), _function("check")
    assert "\nTMPFILES=/etc/tmpfiles.d/digipaddock-hindsight.conf\n" in text
    put = 'put_plain "$HS/hindsight-plugin.tmpfiles.conf" "$TMPFILES" 0644'
    # the folders are made at once (an installed host does not wait for a boot) and before the services' check
    assert install.index(put) < install.index('systemd-tmpfiles --create "$TMPFILES"')
    assert 'want_file "$TMPFILES" cmp -s "$HS/hindsight-plugin.tmpfiles.conf" "$TMPFILES"' in check
    assert 'folders_off "$HS/hindsight-plugin.tmpfiles.conf"' in check and "hindsight_setup.sh install makes it" in check


@pytest.mark.skipif(BASH is None or not hasattr(os, "geteuid"), reason="owners and modes: Linux")
def test_a_shared_folder_an_agent_made_its_own_is_named(tmp_path):
    import pwd

    me = pwd.getpwuid(os.geteuid()).pw_name
    cache, lease = tmp_path / "cache", tmp_path / "engine" / "deepen"
    conf = tmp_path / "plugin.conf"
    conf.write_text(f"# the plugin's folders\nd {cache} 1777 {me} {me} 10d\nd {lease.parent} 0755 {me} {me} -\n"
                    f"d {lease} 1777 {me} {me} 1d\n", encoding="utf-8")
    script = "\n".join(["set -euo pipefail", "settings_of() {", _function("settings_of"), "}",
                        "folders_off() {", _function("folders_off"), "}", f"folders_off '{conf}'"])

    def off():
        proc = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout.splitlines()

    assert off() == [f"{cache}: expected {me}'s with mode 1777", f"{lease.parent}: expected {me}'s with mode 0755",
                     f"{lease}: expected {me}'s with mode 1777"]  # none is there yet
    cache.mkdir()
    lease.mkdir(parents=True)
    cache.chmod(0o1777)
    lease.parent.chmod(0o755)
    lease.chmod(0o700)  # as the plugin makes it for its own user
    assert off() == [f"{lease}: expected {me}'s with mode 1777"]
    lease.chmod(0o1777)
    assert off() == []
    conf.write_text(conf.read_text(encoding="utf-8").replace(f" {me} {me} 10d", " kd-nobody-here kd-nobody-here 10d"),
                    encoding="utf-8")
    assert off() == [f"{cache}: expected kd-nobody-here's with mode 1777"]  # another owner's


# --- the hash lock and the models' commits (KD-9627) ----------------------------------------------------------------

VENV_HARNESS = r"""set -euo pipefail
LOG=$1 OPT=$2 LOCK=$3
VENV=$OPT/venv api=1.1.0 torch=2.14.1 TORCH_INDEX=https://download.pytorch.org/whl/cpu
install() { :; }
chmod() { :; }
python3() {
  echo "python3 $*" >> "$LOG"
  local dir=${@: -1}
  mkdir -p "$dir/bin"
  printf '#!/bin/sh\necho "pip $*" >> "%s"\nexit 0\n' "$LOG" > "$dir/bin/pip"
  printf '#!/bin/sh\n' > "$dir/bin/hindsight-api"
  command chmod 0755 "$dir/bin/pip" "$dir/bin/hindsight-api"
}
"""


def _venv_run(tmp_path, call="ensure_venv; echo venv_changed=$venv_changed"):
    opt = tmp_path / "opt"
    opt.mkdir(exist_ok=True)
    script = tmp_path / "venv.sh"
    script.write_text(VENV_HARNESS + "venv_changed=0\n" + "".join(
        _definition(name) + "\n" for name in ("locked", "lock_venv", "venv_packages", "make_venv",
                                              "ensure_venv")) + call + "\n",
        encoding="utf-8", newline="\n")
    proc = subprocess.run([BASH, str(script), str(tmp_path / "log"), str(opt), str(tmp_path / "lock.txt")],
                          capture_output=True, text=True, timeout=60)
    log = (tmp_path / "log").read_text(encoding="utf-8") if (tmp_path / "log").exists() else ""
    (tmp_path / "log").unlink(missing_ok=True)
    return proc, log, opt


def _lock_venv_name(lock: Path) -> str:
    import hashlib

    return "venv-1.1.0-" + hashlib.sha256(lock.read_bytes()).hexdigest()[:12]


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_without_a_lock_the_venv_is_made_once_as_before(tmp_path):
    proc, log, opt = _venv_run(tmp_path)
    assert proc.returncode == 0, proc.stderr
    pip = [line for line in log.splitlines() if line.startswith("pip ")]
    assert pip[0] == "pip install -q --disable-pip-version-check --no-input --upgrade pip"
    assert "torch==2.14.1" in pip[1] and "hindsight-api==1.1.0" in pip[2] and "--require-hashes" not in log
    # torch's +cpu build from its index, its dependencies at PyPI's versions: the index keeps old ones (filelock, setuptools)
    assert ("--index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple "
            "torch==2.14.1") in pip[1]
    assert (opt / "venv").resolve() == (opt / "venv-1.1.0").resolve() and "venv_changed=0" in proc.stdout
    proc, log, _ = _venv_run(tmp_path)  # a server that has one keeps it
    assert log == "" and "venv_changed=0" in proc.stdout


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_lock_builds_its_venv_from_the_lock_alone(tmp_path):
    lock = tmp_path / "lock.txt"
    lock.write_text("torch==2.14.1+cpu \\\n    --hash=sha256:" + "1" * 64 + "\n", encoding="utf-8")
    proc, log, opt = _venv_run(tmp_path)
    assert proc.returncode == 0, proc.stderr
    pip = [line for line in log.splitlines() if line.startswith("pip ")]
    assert pip == [
        "pip install -q --disable-pip-version-check --no-input --require-hashes --only-binary=:all: --no-deps "
        f"--index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple -r {lock}",
        "pip check --disable-pip-version-check",
    ]  # no --upgrade pip, no resolver
    assert (opt / "venv").resolve() == (opt / _lock_venv_name(lock)).resolve()
    assert "venv_changed=0" in proc.stdout  # a first venv: the services start on it, nothing to restart
    proc, log, _ = _venv_run(tmp_path)
    assert log == "" and "venv_changed=0" in proc.stdout  # the same lock: kept


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_a_new_lock_builds_a_new_venv_and_keeps_the_old(tmp_path):
    lock = tmp_path / "lock.txt"
    _venv_run(tmp_path)  # a venv made before the lock
    lock.write_text("x==1 \\\n    --hash=sha256:" + "1" * 64 + "\n", encoding="utf-8")
    proc, _, opt = _venv_run(tmp_path)
    assert "venv_changed=1" in proc.stdout  # the running services restart on the new one
    first = opt / _lock_venv_name(lock)
    lock.write_text("x==2 \\\n    --hash=sha256:" + "2" * 64 + "\n", encoding="utf-8")
    proc, _, _ = _venv_run(tmp_path)
    assert "venv_changed=1" in proc.stdout
    assert (opt / "venv").resolve() == (opt / _lock_venv_name(lock)).resolve()
    assert first.is_dir() and (opt / "venv-1.1.0").is_dir()  # a rollback is the link back


def test_the_restart_covers_a_new_venv():
    assert RESTART_HINDSIGHT in _function("install_all")
    assert "\nvenv_changed=0\n" in _text() and "[ ! -e \"$VENV\" ] || venv_changed=1" in _function("ensure_venv")


def test_check_wants_the_locks_venv_and_warns_without_a_lock():
    check = _function("check")
    assert 'problems+=("$VENV is not the venv of the lock $LOCK' in check
    assert 'unpinned+=("no hash lock $LOCK for this machine' in check
    # said only once the check passes, as a warning
    assert check.index("exit 1") < check.index("printf 'hindsight: warning — %s\\n' \"${unpinned[@]}\"")
    assert "LOCK=$HS/requirements-$(uname -m).txt\n" in _text()


def test_lock_changes_nothing_on_the_host():
    lock = _function("build_lock")
    assert "mktemp -d" in lock and "trap \"rm -rf '$tmp'\" EXIT" in lock
    assert '$VENV' not in lock and "$OPT" not in lock and "systemctl" not in lock and "runuser" not in lock
    assert 'venv_packages "$tmp/venv"' in lock  # the same pip calls as a venv without a lock
    assert ('kd_wheel_lock "$tmp/venv" "$tmp" "$(uname -m)" -- --index-url "$TORCH_INDEX" '
            "--extra-index-url https://pypi.org/simple") in lock
    assert _mode("lock").strip() == "build_lock" and _mode("models").strip() == "models"


def test_the_units_load_the_models_offline():
    for unit in ("hindsight-api.service", "hindsight-worker.service"):
        env = next(line for line in (HS / unit).read_text(encoding="utf-8").splitlines()
                   if line.startswith("Environment=PATH="))
        assert " HF_HUB_OFFLINE=1" in env, unit


def test_install_fetches_the_pinned_commits_and_pins_the_caches_main():
    warm = _function("warm_models")
    assert "SentenceTransformer(sys.argv[1], revision=sys.argv[3] or None)" in warm
    assert "CrossEncoder(sys.argv[2], revision=sys.argv[4] or None)" in warm
    assert '[ -z "$emb_rev" ] || as_cache_owner pin "$(hf_cache)" "$emb" "$emb_rev"' in warm
    assert '[ -z "$rer_rev" ] || as_cache_owner pin "$(hf_cache)" "$rer" "$rer_rev"' in warm
    assert warm.index("HF_HUB_OFFLINE=0") < warm.index("as_cache_owner pin")
    # the base user's cache is written by the base user only
    assert 'runuser -u "$base" -- /usr/bin/python3 -I "$PIN" "$@"' in _definition("as_cache_owner")


def _models_run(tmp_path, call, pins):
    from kd import model_pin

    cache = tmp_path / "hub"
    for repo, main in (("org/emb", "a" * 40), ("org/rer", "b" * 40)):
        model = model_pin.folder(cache, repo)
        (model / "refs").mkdir(parents=True)
        (model / "refs" / "main").write_text(main, encoding="ascii")
        (model / "snapshots" / main).mkdir(parents=True)
    env = tmp_path / "env"
    env.write_text("HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL=org/emb\nHINDSIGHT_API_RERANKER_LOCAL_MODEL=org/rer\n",
                   encoding="utf-8")
    script = "\n".join([
        "set -euo pipefail", f"ENV='{env}'", "problems=() unpinned=()",
        f"hf_cache() {{ echo '{cache}'; }}",
        f"as_cache_owner() {{ '{sys.executable}' -I '{REPO / 'common' / 'kd' / 'model_pin.py'}' \"$@\"; }}",
        "version() { case $1 in " + " ".join(f"{k}) echo '{v}' ;;" for k, v in pins.items()) + " *) echo ;; esac; }",
        *(_definition(name) for name in ("env_value", "model_of", "models", "check_models")),
        call,
    ])
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_models_prints_the_commits_the_cache_loads(tmp_path):
    proc = _models_run(tmp_path, "models", {})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [f"hindsight_embeddings_revision {'a' * 40} org/emb",
                                        f"hindsight_reranker_revision {'b' * 40} org/rer"]


@pytest.mark.skipif(BASH is None, reason="no bash")
def test_check_fails_when_the_server_would_load_another_snapshot(tmp_path):
    call = 'check_models; printf "P %s\\n" "${problems[@]}"; printf "U %s\\n" "${unpinned[@]}"'
    proc = _models_run(tmp_path, call, {"hindsight_embeddings_revision": "a" * 40,
                                        "hindsight_reranker_revision": "b" * 40})
    assert proc.returncode == 0 and proc.stdout.split() == ["P", "U"], proc.stdout + proc.stderr
    proc = _models_run(tmp_path / "2", call, {"hindsight_embeddings_revision": "c" * 40})
    lines = proc.stdout.splitlines()
    assert lines[0] == (f"P org/emb: the cache loads {'a' * 40}, the version catalog pins {'c' * 40} — "
                        "hindsight_setup.sh install fetches and pins it")
    assert lines[1].startswith("U the reranker model org/rer has no pinned commit")
