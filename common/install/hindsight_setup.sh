#!/usr/bin/env bash
# Hindsight, the agents' memory server, run as root:
#   hindsight_setup.sh install|check|disable|lock|models
# install: brings the server to the code's, every step idempotent, so a run that stopped half-way is finished by the
#   next: PostgreSQL's config only on a cluster that holds no other service's database (reloaded; restarted only
#   for a setting that needs it) — a shared cluster is never written or restarted, what it lacks is the owner's
#   step (exit 3) — the role hindsight with its settings (they reach only its own connections),
#   the database and its extensions, the models in the base user's cache (loaded offline; only a missing one is
#   fetched — at the commit common/install/versions.json pins, and the cache's main then names that commit, so the
#   server, which loads main offline, loads it), the units rendered, the services enabled and started, the plugin's
#   shared temp folders (common/hindsight/hindsight-plugin.tmpfiles.conf) made root's and open to every agent. The
#   venv behind the link /opt/hindsight/venv: with the hash lock of this machine (common/hindsight/
#   requirements-<arch>.txt) /opt/hindsight/venv-<version>-<the lock's hash>, built from the lock alone; a new lock
#   builds a new one, the link moves to it and the services restart (the old folder stays for a rollback by the
#   link). Without a lock, as before KD-9627: /opt/hindsight/venv-<version> (torch from the CPU index, hindsight-api
#   pinned in common/install/versions.json, the rest as PyPI resolves it), made once and then kept. Made once and
#   then kept, as on a live host: the env from
#   common/hindsight/coding-agent.env.example with a fresh database password and tenant key (root 0600, written
#   whole). An env made by an older tree gets the example's settings it lacks appended — a value already there,
#   the secrets included, is never changed — and only then do the two services restart; otherwise a running
#   server restarts for nothing. Then check. PostgreSQL and pgvector themselves are only checked
#   (prereq.sh --hindsight): their vendor's apt repository is the owner's call. Network: PyPI, the PyTorch index and
#   huggingface.co during install only.
#   Exit 3: a step that is the owner's (a shared cluster's setting or restart), the lines above say which.
# check: the same state, changing nothing; exit 1 with the reasons — one line when nothing of Hindsight's is there
#   yet (a first install). A shared cluster's warnings are said only by a check that passes, once a run, and so is
#   what is not pinned (no lock for this machine, a model without a pinned commit). A pinned model whose cache would
#   give the server another snapshot is a problem.
# disable: the services and the backup timer stop and are disabled; the database, venv and env stay.
# lock: (network) the hash lock of this machine's venv, built in a scratch venv by the same pip calls as a venv
#   without a lock and printed — the content of common/hindsight/requirements-<arch>.txt, committed in a PR.
# models: prints "<key> <commit> <repository>" for the two models of the env — the commit the base user's cache
#   loads (its refs/main), for versions.json in a PR.
#   lock and models change nothing on the host.
set -euo pipefail
TREE=$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." >/dev/null && pwd -P)
HS=$TREE/common/hindsight
ENV=/etc/hindsight/coding-agent.env
OPT=/opt/hindsight
VENV=$OPT/venv
UNITS=/etc/systemd/system
BACKUP=/usr/local/sbin/hindsight-backup.sh
TMPFILES=/etc/tmpfiles.d/digipaddock-hindsight.conf
HEALTH=http://127.0.0.1:9077/health
LOCK=$HS/requirements-$(uname -m).txt
PIN=$TREE/common/kd/model_pin.py
TORCH_INDEX=https://download.pytorch.org/whl/cpu
USAGE="usage: hindsight_setup.sh install|check|disable|lock|models"

mode=${1:-}
case $mode in
  install|check|disable|lock|models) ;;
  *) echo "$USAGE" >&2; exit 2 ;;
esac
[ $# -eq 1 ] || { echo "$USAGE" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }
# root's cwd (/root 0700) is closed to runuser of postgres and of the base user
cd /
# shellcheck source=lib/naming.sh
. "$TREE/common/install/lib/naming.sh"
version() { /usr/bin/python3 -I "$TREE/common/kd/install_catalog.py" version "$1"; }
pg=$(version postgresql) && api=$(version hindsight_api) && torch=$(version torch) \
  || { echo "the version catalog is unreadable" >&2; exit 1; }
CONF=/etc/postgresql/$pg/main/conf.d/hindsight.conf
base=$(kd_user base)
# the dumps' directory is the host's (host.json backup_dir); the backup unit gets the same value rendered
DUMPS=$(/usr/bin/python3 -I "$TREE/common/kd/naming.py" host backup_dir)/hindsight

psql_root() { runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 "$@"; }
ask() { runuser -u postgres -- psql -X -Atq "$@" 2>/dev/null || true; }
env_value() { sed -n "s/^$1=//p" "$ENV"; }

settings_of() {
  grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$1"
}

# the settings, not the bytes: a header comment of an older tree is not a difference
same_conf() {
  [ -f "$CONF" ] && [ "$(settings_of "$HS/postgresql-hindsight.conf")" = "$(settings_of "$CONF")" ]
}

# a value of the code's cluster config: what Hindsight needs of any cluster it runs in
conf_value() {
  sed -n "s/^$1[[:space:]]*=[[:space:]]*//p" "$HS/postgresql-hindsight.conf"
}

# The role's own settings: they reach only Hindsight's connections, never another database of the cluster — the
# vector index's search depth, long consolidation statements, the UTC its engine counts days in (date_trunc without
# a zone), its memory per statement and its slow-statement log.
ROLE_SETTINGS=(hnsw.ef_search=200 hnsw.iterative_scan=strict_order hnsw.max_scan_tuples=4000 statement_timeout=600s
               pg_trgm.similarity_threshold=0.15 timezone=UTC work_mem=8MB maintenance_work_mem=256MB
               effective_cache_size=1GB log_min_duration_statement=2000)

# the databases of the cluster that are neither Hindsight's nor PostgreSQL's own, space-separated: none — the cluster
# is Hindsight's to configure and restart; any — it is shared. Fails when the server does not answer.
foreign_databases() {
  runuser -u postgres -- psql -X -Atq -v ON_ERROR_STOP=1 -c "select coalesce(string_agg(datname, ' ' order by datname), '')
    from pg_database where datname not in ('postgres', 'template0', 'template1', 'hindsight')"
}

# What Hindsight needs of a shared cluster, which install does not change there: "need: …" — the owner's step,
# "warn: …" — said and passed.
shared_cluster_report() {
  local need have moved
  need=$(conf_value max_connections)
  have=$(ask -c "select current_setting('max_connections')")
  [ -n "$have" ] && [ "$have" -ge "$need" ] || echo "need: max_connections is ${have:-unknown}, Hindsight needs at least \
$need (its API and worker pools of 100 connections each and a reserve): set max_connections = $need in a file of \
/etc/postgresql/$pg/main/conf.d and restart postgresql@$pg-main.service when its other databases allow it, then run \
hindsight_setup.sh install again"
  need=$(conf_value shared_buffers)
  [ "$(ask -c "select pg_size_bytes(current_setting('shared_buffers')) >= pg_size_bytes('$need')")" = t ] \
    || echo "warn: shared_buffers is $(ask -c 'show shared_buffers'), $need is advised for Hindsight's vector index"
  if [ -f "$CONF" ]; then
    moved=$({ settings_of "$CONF" || true; } | sed 's/[[:space:]]*=.*//' \
      | { grep -v -x -e max_connections -e shared_buffers || true; } | paste -sd' ' -)
    [ -z "$moved" ] || echo "warn: $CONF of an earlier install sets $moved for every database of the cluster — \
Hindsight takes them from its role now: the owner may remove those lines and reload postgresql@$pg-main.service"
  fi
}

# the report's lines said; false when one is the owner's step
say_report() {
  local line owners=0
  while IFS= read -r line; do
    case $line in
      need:*) echo "hindsight: owner's step — ${line#need: }" >&2; owners=1 ;;
      warn:*) echo "hindsight: warning — ${line#warn: }" >&2 ;;
    esac
  done <<< "$1"
  [ "$owners" = 0 ]
}

# the ROLE_SETTINGS the role does not have yet, one a line (a stored name is canonical — TimeZone — so compared
# lower-cased)
role_settings_missing() {
  local have setting
  have=" $(ask -c "select array_to_string(s.setconfig, ' ') from pg_db_role_setting s join pg_roles r
                   on r.oid = s.setrole where r.rolname = 'hindsight' and s.setdatabase = 0" | tr '[:upper:]' '[:lower:]') "
  for setting in "${ROLE_SETTINGS[@]}"; do
    case $have in *" ${setting,,} "*) ;; *) echo "$setting" ;; esac
  done
}

pg_changed=0
# only the missing ones: a role that has them all changes nothing and restarts nothing
set_role_settings() {
  local setting args=()
  while IFS= read -r setting; do
    [ -z "$setting" ] || args+=(-c "ALTER ROLE hindsight SET ${setting%%=*} = '${setting#*=}'")
  done < <(role_settings_missing)
  [ ${#args[@]} -gt 0 ] || return 0
  psql_root "${args[@]}"
  pg_changed=1
}

# the server rereads its config files on a reload asynchronously: wait until it has (up to ten seconds)
reload_cluster() {
  local before i
  before=$(ask -c "select pg_conf_load_time()")
  systemctl reload "postgresql@$pg-main.service"
  for i in $(seq 1 20); do
    [ "$(ask -c "select pg_conf_load_time()")" = "$before" ] || return 0
    sleep 0.5
  done
}

# Hindsight's own cluster: the code's config written when it differs and reloaded; a restart only for a setting the
# reload could not apply (max_connections, shared_buffers)
own_cluster_conf() {
  same_conf && return 0
  install -o root -g root -m 0644 "$HS/postgresql-hindsight.conf" "$CONF"
  reload_cluster
  [ "$(ask -c "select count(*) from pg_settings where pending_restart")" = 0 ] \
    || systemctl restart "postgresql@$pg-main.service"
  pg_changed=1
}

# check's part of the cluster: on Hindsight's own the config file, on a shared one what it lacks (its warnings kept
# for check to say)
check_cluster() {
  local foreign report line
  if ! foreign=$(foreign_databases 2>/dev/null); then
    problems+=("PostgreSQL $pg does not answer — systemctl status postgresql@$pg-main.service")
  elif [ -z "$foreign" ]; then
    same_conf || problems+=("$CONF: settings differ from $HS/postgresql-hindsight.conf")
  else
    report=$(shared_cluster_report)
    warnings=$(grep '^warn:' <<< "$report" || true)
    while IFS= read -r line; do
      [ -z "$line" ] || problems+=("${line#need: } (a shared cluster: the owner's step)")
    done < <(grep '^need:' <<< "$report" || true)
  fi
  local missing
  missing=$(role_settings_missing | paste -sd' ' -)
  [ -z "$missing" ] || problems+=("the role hindsight lacks $missing — hindsight_setup.sh install sets them")
}

put_rendered() {
  kd_rendered_same "$1" "$2" || kd_install_rendered "$1" "$2" 0644
}

put_plain() {
  cmp -s "$1" "$2" || install -o root -g root -m "$3" "$1" "$2"
}

# The first entry of the venv the API and the worker run (as the base user, with the host's Claude token) that is
# not root's or that a group or others may write: its code — claude_agent_sdk's bundled claude, which gets that token,
# among it — must be root's alone, like /opt/digipaddock-claude (KD-9474). Nothing printed: all root's.
venv_unsafe() {
  local real found
  real=$(readlink -f -- "$VENV") || { echo "$VENV"; return 0; }
  case $real in
    "$OPT"/venv-*) ;;
    *) echo "$VENV -> $real (not a venv of $OPT)"; return 0 ;;
  esac
  # the folder and the link themselves, then everything below the venv (a link's own mode is no write)
  found=$(find "$OPT" "$VENV" -maxdepth 0 \( ! -user root -o \( ! -type l -perm /022 \) \) -print -quit)
  [ -n "$found" ] || found=$(find "$real" -xdev \( ! -user root -o \( ! -type l -perm /022 \) \) -print -quit)
  [ -z "$found" ] || echo "$found"
}

# The folders of a tmpfiles file (the plugin's shared temp folders) that are not its owner's with its mode, a line
# each: one an agent made its own after a boot shuts every other agent's plugin out of it.
folders_off() {
  local dir bits owner
  while read -r _ dir bits owner _; do
    [ "$(stat -c '%U %a' "$dir" 2>/dev/null)" = "$owner ${bits#0}" ] || echo "$dir: expected $owner's with mode $bits"
  done < <(settings_of "$1")
}

# nothing of Hindsight's own on the host yet: the venv, the env and the API's unit — a first install
not_installed() {
  [ ! -e "$VENV" ] && [ ! -e "$ENV" ] && [ ! -e "$UNITS/hindsight-api.service" ]
}

# "not installed" for an installed file that is not there, "differs from the code" for one that is:
# want_file <installed> <the command that compares it>
want_file() {
  local path=$1
  shift
  if [ ! -e "$path" ]; then
    problems+=("$path: not installed")
  else
    "$@" || problems+=("$path: differs from the code")
  fi
}

problems=()
unpinned=()  # what is not pinned by hash or commit, said by check once it passes
warnings=""  # the shared cluster's "warn: …" lines, said by check once it passes
warned=0     # install said them already
check() {
  # a first install's check is one line, not the list of what the install is about to make (KD-9528)
  if not_installed; then
    echo "hindsight: not installed yet — hindsight_setup.sh install makes it" >&2
    exit 1
  fi
  bash "$TREE/common/install/prereq.sh" check --hindsight >/dev/null \
    || problems+=("prerequisites not ready — the prereq lines above")
  check_cluster
  [ "$(ask -c "select 1 from pg_roles where rolname = 'hindsight'")" = 1 ] || problems+=("no role hindsight")
  [ "$(ask -c "select 1 from pg_database where datname = 'hindsight'")" = 1 ] || problems+=("no database hindsight")
  [ "$(ask -d hindsight -c "select string_agg(extname, ' ' order by extname) from pg_extension
                            where extname in ('vector', 'pg_trgm')")" = "pg_trgm vector" ] \
    || problems+=("the database hindsight lacks the extensions vector and pg_trgm")
  if [ ! -x "$VENV/bin/hindsight-api" ]; then
    problems+=("no $VENV/bin/hindsight-api")
  else
    local have
    have=$("$VENV/bin/python" -I -c 'import importlib.metadata as m; print(m.version("hindsight-api"))' 2>/dev/null || true)
    [ "$have" = "$api" ] || problems+=("hindsight-api ${have:-?}, the version catalog has $api")
    local unsafe
    unsafe=$(venv_unsafe 2>&1 | head -n 2 | paste -sd' ' -) || unsafe=${unsafe:-$VENV: not checked}
    [ -z "$unsafe" ] || problems+=("$unsafe: not root's or writable by others — the venv (its bundled claude gets the host's token) must be root's alone")
    if ! locked; then
      unpinned+=("no hash lock $LOCK for this machine: the venv holds what PyPI resolved when it was made")
    elif [ "$(readlink -f -- "$VENV")" != "$(lock_venv)" ]; then
      problems+=("$VENV is not the venv of the lock $LOCK ($(lock_venv)) — hindsight_setup.sh install builds it")
    fi
  fi
  if [ ! -f "$ENV" ]; then
    problems+=("no $ENV")
  else
    [ "$(stat -c '%U:%G %a' "$ENV")" = "root:root 600" ] || problems+=("$ENV: expected root:root 600")
    local key
    for key in HINDSIGHT_API_TENANT_API_KEY HINDSIGHT_API_DATABASE_URL; do
      grep -q "^$key=." "$ENV" || problems+=("$ENV: no $key")
    done
    ! grep -q '@db_password@\|@tenant_key@' "$ENV" || problems+=("$ENV: a placeholder of the example is left")
    local missing
    missing=$(missing_env_lines | cut -d= -f1 | paste -sd' ' -)
    [ -z "$missing" ] || problems+=("$ENV: lacks $missing of the example — hindsight_setup.sh install adds them")
    check_models
  fi
  local unit
  for unit in hindsight-api.service hindsight-worker.service hindsight-backup.timer; do
    want_file "$UNITS/$unit" kd_rendered_same "$HS/$unit" "$UNITS/$unit"
    systemctl is-enabled --quiet "$unit" || problems+=("$unit is disabled")
  done
  want_file "$UNITS/hindsight-backup.service" \
    kd_rendered_same "$HS/hindsight-backup.service" "$UNITS/hindsight-backup.service"
  want_file "$BACKUP" cmp -s "$HS/hindsight-backup.sh" "$BACKUP"
  [ -d "$DUMPS" ] || problems+=("$DUMPS: no dump directory (backup_dir in host.json)")
  want_file "$TMPFILES" cmp -s "$HS/hindsight-plugin.tmpfiles.conf" "$TMPFILES"
  local off
  while IFS= read -r off; do
    problems+=("$off — the plugin's shared folder, hindsight_setup.sh install makes it")
  done < <(folders_off "$HS/hindsight-plugin.tmpfiles.conf")
  systemctl is-active --quiet hindsight-worker.service || problems+=("hindsight-worker is not running")
  if systemctl is-active --quiet hindsight-api.service; then
    curl -fs -m 10 -o /dev/null "$HEALTH" || problems+=("hindsight-api does not answer on $HEALTH — journalctl -u hindsight-api")
  else
    problems+=("hindsight-api is not running — journalctl -u hindsight-api")
  fi
  # the shared cluster's warnings once a pass: not with the problems (the install that follows says them) and not
  # after an install that said them (KD-9528)
  if [ ${#problems[@]} -gt 0 ]; then
    printf 'hindsight: %s\n' "${problems[@]}" >&2
    exit 1
  fi
  [ "$warned" = 1 ] || say_report "$warnings" || true
  [ ${#unpinned[@]} -eq 0 ] || printf 'hindsight: warning — %s\n' "${unpinned[@]}" >&2
  echo "hindsight: ok ($api, PostgreSQL $pg)"
}

# a new env: the role's password set to the one it carries, a new tenant key
write_env() {
  local password key tmp
  password=$(openssl rand -hex 24)
  key=$(openssl rand -hex 32)
  install -d -o root -g root -m 0755 "$(dirname "$ENV")"
  tmp=$(umask 077; mktemp "$ENV.XXXXXX")
  sed -e "s|@db_password@|$password|" -e "s|@tenant_key@|$key|" "$HS/coding-agent.env.example" > "$tmp"
  chown root:root "$tmp"
  chmod 0600 "$tmp"
  # the env is the one keeper of the password: a role left without its env gets the new one
  printf "ALTER ROLE hindsight LOGIN PASSWORD '%s';\n" "$password" | psql_root || { rm -f "$tmp"; exit 1; }
  mv -f "$tmp" "$ENV"
}

# the example's settings an env made by an older tree lacks, one line each; a secret's line is never among them
# (the env keeps its own, and check says when one is missing)
missing_env_lines() {
  local line key
  while IFS= read -r line || [ -n "$line" ]; do
    case $line in '' | '#'* | *@db_password@* | *@tenant_key@*) continue ;; esac
    key=${line%%=*}
    grep -q "^$key=" "$ENV" || printf '%s\n' "$line"
  done < "$HS/coding-agent.env.example"
}

# appends them, the file written whole as write_env does; true when it added any
add_env_settings() {
  local missing tmp
  missing=$(missing_env_lines)
  [ -n "$missing" ] || return 1
  tmp=$(umask 077; mktemp "$ENV.XXXXXX")
  { sed -e '$a\' "$ENV"; printf '%s\n' "$missing"; } > "$tmp"
  chown root:root "$tmp"
  chmod 0600 "$tmp"
  mv -f "$tmp" "$ENV"
  echo "hindsight: $ENV — added $(printf '%s\n' "$missing" | cut -d= -f1 | paste -sd' ' -)"
}

# the locale archive is newer than the running server: the server does not see a locale generated after its start
locale_newer_than_server() {
  local archive=/usr/lib/locale/locale-archive started
  [ -f "$archive" ] || return 1
  started=$(ask -c "select extract(epoch from pg_postmaster_start_time())::bigint")
  [ -n "$started" ] && [ "$(stat -c %Y "$archive")" -gt "$started" ]
}

# PostgreSQL's side, every install: each step only when it differs or is missing
# (a shared cluster — other services' databases in it — is neither written nor restarted: exit 3 for the owner's step)
server_db() {
  local foreign
  foreign=$(foreign_databases) \
    || { echo "hindsight: PostgreSQL $pg does not answer — systemctl status postgresql@$pg-main.service" >&2; exit 1; }
  if [ -z "$foreign" ]; then
    own_cluster_conf
  else
    echo "hindsight: the cluster of PostgreSQL $pg holds other databases ($foreign): install changes none of its settings and never restarts it"
    warned=1
    say_report "$(shared_cluster_report)" || exit 3
  fi
  locale -a | grep -qix 'en_US.utf8' || locale-gen en_US.UTF-8
  [ "$(ask -c "select 1 from pg_roles where rolname = 'hindsight'")" = 1 ] || psql_root -c "CREATE ROLE hindsight LOGIN"
  if [ "$(ask -c "select 1 from pg_database where datname = 'hindsight'")" != 1 ]; then
    # generated by this run or an earlier one while the server ran: invalid LC_COLLATE locale name without a restart
    if locale_newer_than_server; then
      if [ -n "$foreign" ]; then
        echo "hindsight: owner's step — the server of the shared cluster started before the locale en_US.UTF-8 was \
generated and does not see it: restart postgresql@$pg-main.service when its other databases allow it, then run \
hindsight_setup.sh install again" >&2
        exit 3
      fi
      systemctl restart "postgresql@$pg-main.service"
    fi
    psql_root -c "CREATE DATABASE hindsight OWNER hindsight ENCODING 'UTF8' LC_COLLATE 'en_US.UTF-8'
                  LC_CTYPE 'en_US.UTF-8' TEMPLATE template0"
  fi
  psql_root -d hindsight -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm;"
  set_role_settings
}

locked() { [ -f "$LOCK" ] && grep -q -- '--hash=sha256:' "$LOCK"; }
# the venv of this machine's lock
lock_venv() { echo "$OPT/venv-$api-$(sha256sum "$LOCK" | cut -c1-12)"; }

# what a venv without a lock holds: torch from the CPU index, hindsight-api and what PyPI resolves for them. torch's
# +cpu build sorts above PyPI's own, and its dependencies come at PyPI's versions: the CPU index keeps old ones
# (filelock, setuptools) that hindsight-api's resolve would leave in place (KD-9627)
venv_packages() {
  "$1/bin/pip" install -q --disable-pip-version-check --no-input --upgrade pip
  "$1/bin/pip" install -q --disable-pip-version-check --no-input --index-url "$TORCH_INDEX" \
    --extra-index-url https://pypi.org/simple "torch==$torch"
  "$1/bin/pip" install -q --disable-pip-version-check --no-input --only-binary=:all: "hindsight-api==$api"
}

# make_venv <dir>: a fresh venv in <dir> (from the lock when there is one), then the link points at it
make_venv() {
  local dir=$1
  rm -rf "$dir"
  install -d -o root -g root -m 0755 "$OPT"
  python3 -m venv "$dir"
  if locked; then
    # the lock alone: every package and its hash, wheels only, no resolver; torch's +cpu build is on its own index
    "$dir/bin/pip" install -q --disable-pip-version-check --no-input --require-hashes --only-binary=:all: --no-deps \
      --index-url "$TORCH_INDEX" --extra-index-url https://pypi.org/simple -r "$LOCK"
    "$dir/bin/pip" check --disable-pip-version-check
  else
    venv_packages "$dir"
  fi
  chmod -R go+rX "$dir"
  [ -L "$VENV" ] || rm -rf "$VENV"  # a broken venv without hindsight-api, never a link's target
  ln -sfn "$dir" "$VENV"
}

venv_changed=0
# The venv behind the link: the lock's — a new lock, a new venv (the running services restart on it, the old folder
# stays for a rollback by the link); without a lock made once and kept, a server that has one keeps it
ensure_venv() {
  if locked; then
    if [ "$(readlink -f -- "$VENV")" != "$(lock_venv)" ] || [ ! -x "$(lock_venv)/bin/hindsight-api" ]; then
      [ ! -e "$VENV" ] || venv_changed=1
      make_venv "$(lock_venv)"
    fi
  else
    [ -x "$VENV/bin/hindsight-api" ] || make_venv "$OPT/venv-$api"
  fi
}

# The lock: the pip calls of a venv without one, in a scratch venv; the wheels of this machine (torch's index
# differs per machine, so each machine's lock is made on it).
build_lock() {
  local tmp
  tmp=$(mktemp -d)
  # expanded now: the EXIT trap runs after the function, when the local is gone
  trap "rm -rf '$tmp'" EXIT
  python3 -m venv "$tmp/venv" >&2
  venv_packages "$tmp/venv" >&2
  echo "# Hindsight's venv (KD-9627): hindsight_setup.sh lock, $(date -u +%F), $(python3 -V), $(uname -m)."
  echo "# hindsight-api==$api, torch==$torch from $TORCH_INDEX; wheels for $(uname -m) Linux only."
  # shellcheck source=lib/wheel_lock.sh
  . "$TREE/common/install/lib/wheel_lock.sh"
  kd_wheel_lock "$tmp/venv" "$tmp" "$(uname -m)" -- --index-url "$TORCH_INDEX" --extra-index-url https://pypi.org/simple
}

home_of() { getent passwd "$1" | cut -d: -f6; }
# the base user's Hugging Face cache, where the server reads the models
hf_cache() { echo "$(home_of "$base")/.cache/huggingface/hub"; }
# model_pin.py as the cache's owner: root never writes into the base user's home by a name
as_cache_owner() { runuser -u "$base" -- /usr/bin/python3 -I "$PIN" "$@"; }

# the env's model of a kind (embeddings, reranker)
model_of() {
  local var=HINDSIGHT_API_${1^^}_LOCAL_MODEL
  env_value "$var"
}

# The two models of the env: "<versions.json key> <the commit the cache loads> <repository>", a line each
models() {
  [ -f "$ENV" ] || { echo "hindsight: no $ENV — hindsight_setup.sh install makes it" >&2; exit 1; }
  local kind repo rev
  for kind in embeddings reranker; do
    repo=$(model_of "$kind")
    rev=$(as_cache_owner show "$(hf_cache)" "$repo")
    echo "hindsight_${kind}_revision $rev $repo"
  done
}

# check's part of the models: each pinned one loads as its commit; what is not pinned said as a warning
check_models() {
  local kind repo rev why
  for kind in embeddings reranker; do
    repo=$(model_of "$kind")
    rev=$(version "hindsight_${kind}_revision")
    if [ -z "$rev" ]; then
      unpinned+=("the $kind model $repo has no pinned commit: the server loads what its main was when fetched")
    elif ! why=$(as_cache_owner check "$(hf_cache)" "$repo" "$rev" 2>&1); then
      problems+=("${why#model_pin: } — hindsight_setup.sh install fetches and pins it")
    fi
  done
}

# the models where the server reads them offline (the base user's cache): loaded from it when there, else fetched —
# each at its pinned commit when versions.json pins one; then the cache's main names that commit, because the server
# loads the model without a revision
warm_models() {
  local emb rer emb_rev rer_rev home
  emb=$(model_of embeddings) rer=$(model_of reranker)
  emb_rev=$(version hindsight_embeddings_revision) rer_rev=$(version hindsight_reranker_revision)
  local load=('import sys; from sentence_transformers import SentenceTransformer, CrossEncoder; SentenceTransformer(sys.argv[1], revision=sys.argv[3] or None); CrossEncoder(sys.argv[2], revision=sys.argv[4] or None)'
              "$emb" "$rer" "$emb_rev" "$rer_rev")
  home=$(home_of "$base")
  runuser -u "$base" -- env HOME="$home" HF_HUB_OFFLINE=1 "$VENV/bin/python" -I -c "${load[@]}" >/dev/null 2>&1 \
    || runuser -u "$base" -- env HOME="$home" HF_HUB_OFFLINE=0 "$VENV/bin/python" -I -c "${load[@]}"
  [ -z "$emb_rev" ] || as_cache_owner pin "$(hf_cache)" "$emb" "$emb_rev"
  [ -z "$rer_rev" ] || as_cache_owner pin "$(hf_cache)" "$rer" "$rer_rev"
}

install_all() {
  bash "$TREE/common/install/prereq.sh" check --hindsight \
    || { echo "hindsight: PostgreSQL $pg and pgvector first — the commands above" >&2; exit 1; }
  server_db
  # the password and the tenant key: made once, a server that has them keeps them
  ensure_venv
  [ -f "$ENV" ] || write_env
  local env_added=0
  add_env_settings && env_added=1
  warm_models
  local unit
  for unit in hindsight-api.service hindsight-worker.service hindsight-backup.timer; do
    put_rendered "$HS/$unit" "$UNITS/$unit"
  done
  put_rendered "$HS/hindsight-backup.service" "$UNITS/hindsight-backup.service"
  put_plain "$HS/hindsight-backup.sh" "$BACKUP" 0755
  if [ ! -d "$DUMPS" ]; then
    # an existing parent (a deployment's backup tree) keeps its owner and mode
    [ -d "$(dirname "$DUMPS")" ] || install -d -o root -g root -m 0755 "$(dirname "$DUMPS")"
    install -d -o postgres -g postgres -m 0700 "$DUMPS"
  fi
  # the plugin's shared temp folders: root's and open to every agent now and after every boot (a folder an agent
  # already made its own is taken over, its entries stay)
  put_plain "$HS/hindsight-plugin.tmpfiles.conf" "$TMPFILES" 0644
  systemd-tmpfiles --create "$TMPFILES"
  systemctl daemon-reload
  systemctl enable --now hindsight-api.service hindsight-worker.service hindsight-backup.timer
  # a running server reads its env at start, and its pools' connections take the role's settings when they connect:
  # settings just added or changed take effect only now, and so does a new venv
  [ "$env_added" = 0 ] && [ "$pg_changed" = 0 ] && [ "$venv_changed" = 0 ] || systemctl restart hindsight-api.service hindsight-worker.service
  local i
  # the first start loads torch and the models: up to five minutes. A refused attempt is normal meanwhile —
  # curl -s keeps it quiet; on a timeout the check after the install says why in one line
  for i in $(seq 1 60); do
    curl -fs -m 5 -o /dev/null "$HEALTH" && break
    sleep 5
  done
  echo "hindsight: the next stage_setup.sh installs the agents' clients (bootstrap.sh does it itself)"
}

case $mode in
  install)
    install_all
    check
    ;;
  check) check ;;
  lock) build_lock ;;
  models) models ;;
  disable)
    if systemctl cat hindsight-api.service >/dev/null 2>&1; then
      systemctl disable --now hindsight-api.service hindsight-worker.service hindsight-backup.timer
    fi
    ;;
esac
