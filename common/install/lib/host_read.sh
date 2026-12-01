# The host reader's read ACL on a platform tree of the host.read catalog (common/coordination/host-read.json).
# Source it after naming.sh.
#   kd_host_read_grant <dir>   give the host reader (kd_user observe) read on <dir> and what it holds, by descriptor
#     (common/kd/acl_walk.py: a link is never followed); nothing while the reader does not exist yet — host.read's
#     install grants every catalog directory there is when it comes. host_read_setup.sh install calls it for each
#     one, and an installer that makes such a directory calls it right after: host.read may be installed before the
#     directory exists (KD-9510: the sysadmin's admin-proposals failed host.read's check on a new host).
KD_ACL_WALK_PY=$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." >/dev/null && pwd -P)/kd/acl_walk.py
kd_host_read_grant() {
  local observe
  observe=$(kd_user observe) || return 1
  id "$observe" >/dev/null 2>&1 || return 0
  /usr/bin/python3 -I "$KD_ACL_WALK_PY" "$1" "$observe"
}
