# Rollout window of the sysadmin monitor: what a root installer changes on this host while it runs is taken
# into the monitor's security baseline (kd-monitor expect begin|end) instead of raising sec:* alerts; changes made
# outside the window still alert. Source it from an entry script and re-run the script inside the window:
#   kd_expect_run "<label>" bash "$0" "$@"; exit $?
# Inside an open window (KD_EXPECT_OPEN=1, nested installers) and for non-root it just runs the command. The window
# never fails an install: no snapshot — a warning, and the command runs as usual. A host the monitor does not watch
# yet (no monitor, no sysadmin user, or this host not connected: a fresh host before deploy_target.sh) raises no sec
# alerts either — one plain line instead of the monitor's refusal and the warning.
if ! declare -F kd_user >/dev/null; then
  # shellcheck source=naming.sh
  . "$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null && pwd -P)/naming.sh"
fi

# begin|end <label>: kd-monitor under the sysadmin's own user, with its home and nothing else; exit 4 — the monitor
# does not watch this host yet (kd-monitor expect answers 4 for a server that is not connected)
kd_expect_monitor() {
  local user home monitor
  monitor=/usr/local/bin/$(kd_cmd kd-monitor) || return 1  # the host's name of the command
  [ -x "$monitor" ] || return 4
  user=$(kd_user agent sysadmin 2>/dev/null) || return 4
  home=$(getent passwd "$user" | cut -d: -f6) || return 4
  [ -n "$home" ] || return 4
  runuser -u "$user" -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$home" LANG=C.UTF-8 \
    "$monitor" expect "$1" --label "$2"
}

kd_expect_run() {  # <label> <command…>
  local label=$1 rc=0 opened=0 begin=0 err
  shift
  if [ -n "${KD_EXPECT_OPEN-}" ] || [ "$(id -u)" != 0 ]; then
    "$@" || rc=$?
    return $rc
  fi
  # the monitor's stderr is held back: its refusal for a host it does not watch is not a fault
  { err=$(kd_expect_monitor begin "$label" 2>&1 1>&3 3>&-) || begin=$?; } 3>&1
  if [ $begin = 4 ]; then
    echo "monitor: this host is not watched yet — no rollout window; that is normal until deploy_target.sh <this host's alias>"
  else
    [ -z "$err" ] || printf '%s\n' "$err" >&2
    if [ $begin = 0 ]; then
      opened=1
    else
      echo "warning: the monitor's rollout window did not open — this install's changes will raise sec alerts" >&2
    fi
  fi
  KD_EXPECT_OPEN=1 "$@" || rc=$?
  if [ $opened = 1 ] && ! kd_expect_monitor end "$label"; then
    echo "warning: the monitor's rollout window did not close — it expires by itself, the changes will raise sec alerts" >&2
  fi
  return $rc
}
