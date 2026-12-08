#!/usr/bin/env bash
# The pins of the platform's venvs and models, taken on this host as root by the factory's component.install with the
# owner's signature (KD-9627):
#   pins_setup.sh lock|models
# lock: develop_setup.sh lock and hindsight_setup.sh lock — the hash locks of the developer's test tools and of
#   Hindsight's venv for this machine (network: PyPI and the PyTorch index; scratch venvs only).
# models: transcribe_setup.sh models and hindsight_setup.sh models — the commits the models' caches load.
# Neither changes the host beyond its own folder: each result is written whole into /var/log/digipaddock-pins (root:
# <observe> 0750), stdout as <file> and stderr as <file>.log (root:<observe> 0640), so the developer reads them with
# kd-host-read cat pins/<file> and commits them in a PR — the factory's thread keeps only a masked tail, which a lock
# does not fit in. A step that fails keeps the file of the run before and says why; then exit 1.
set -euo pipefail
REPO=/opt/digipaddock
OUT=/var/log/digipaddock-pins
USAGE="usage: pins_setup.sh lock|models"

mode=${1:-}
case $mode in
  lock|models) ;;
  *) echo "$USAGE" >&2; exit 2 ;;
esac
[ $# -eq 1 ] || { echo "$USAGE" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }
cd /
# shellcheck source=lib/naming.sh
. "$REPO/common/install/lib/naming.sh"
observe=$(kd_user observe)
id "$observe" >/dev/null 2>&1 || { echo "no user $observe — first new_agent.sh --install <agent> with host.read" >&2; exit 1; }
install -d -o root -g "$observe" -m 0750 "$OUT"

failed=0
# take <file> <script> <mode>: the script's stdout into $OUT/<file>, its stderr into $OUT/<file>.log
take() {
  local file=$1 tmp rc=0
  shift
  tmp=$(mktemp "$OUT/.$file.XXXXXX")
  bash "$REPO/$1" "$2" > "$tmp" 2> "$OUT/$file.log" || rc=$?
  chown "root:$observe" "$OUT/$file.log"
  chmod 0640 "$OUT/$file.log"
  if [ "$rc" != 0 ] || [ ! -s "$tmp" ]; then
    rm -f "$tmp"
    echo "pins: $file — $1 $2 failed (exit $rc): kd-host-read tail -n 40 pins/$file.log"
    tail -n 5 "$OUT/$file.log" || true
    failed=1
    return 0
  fi
  chown "root:$observe" "$tmp"
  chmod 0640 "$tmp"
  mv -f "$tmp" "$OUT/$file"
  echo "pins: $file — $(wc -l < "$OUT/$file") lines, sha256 $(sha256sum "$OUT/$file" | cut -c1-12): kd-host-read cat pins/$file"
}

case $mode in
  lock)
    take requirements-dev-lock.txt agents/dev/install/develop_setup.sh lock
    take "requirements-$(uname -m).txt" common/install/hindsight_setup.sh lock
    ;;
  models)
    take whisper-models.txt common/install/transcribe_setup.sh models
    take hindsight-models.txt common/install/hindsight_setup.sh models
    ;;
esac
exit "$failed"
