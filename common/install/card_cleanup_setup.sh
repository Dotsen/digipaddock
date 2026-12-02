#!/usr/bin/env bash
# The one-time cleanup of what closed cards left before the daily job's first run, run as root by the factory's
# component.install with the owner's signature (KD-9546):
#   card_cleanup_setup.sh accumulated|report|other
# accumulated: kd-card-cleanup run --include-accumulated — the daily job's rules without its first-run boundary
#   (every deletion as the agent's own user, never through a link; each thing kept is a line with its reason), the
#   boundary then goes back to what the run covered; the folders of dev's work/ that are neither a clone nor a
#   card's worktree are only listed, for the owner's decision.
# report: the same with --report — deletes nothing, lists what is due.
# other: kd-card-cleanup remove-other — deletes those listed folders, as dev, once the owner decided so.
# Refused while the daily digipaddock-card-cleanup.service runs: the two never work on the same folders at once.
set -euo pipefail
REPO=/opt/digipaddock
UNIT=digipaddock-card-cleanup.service
STATE_DIR=/var/lib/digipaddock/card-cleanup
USAGE="usage: card_cleanup_setup.sh accumulated|report|other"

mode=${1:-}
case $mode in
  accumulated|report|other) ;;
  *) echo "$USAGE" >&2; exit 2 ;;
esac
[ $# -eq 1 ] || { echo "$USAGE" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }
cd /
if systemctl is-active --quiet "$UNIT"; then
  echo "$UNIT is running now: try again after it ends" >&2
  exit 1
fi
install -d -m 0700 -o root -g root "$STATE_DIR"
case $mode in
  accumulated) exec /usr/bin/python3 -I "$REPO/common/bin/kd-card-cleanup" run --include-accumulated ;;
  report) exec /usr/bin/python3 -I "$REPO/common/bin/kd-card-cleanup" run --report --include-accumulated ;;
  other) exec /usr/bin/python3 -I "$REPO/common/bin/kd-card-cleanup" remove-other ;;
esac
