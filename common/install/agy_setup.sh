#!/usr/bin/env bash
# The Antigravity CLI (agy) for the council's Gemini critics, run as root (KD-9502):
#   agy_setup.sh install|check
# The one agy binary a critic of the council and kd-agy run, as the agent user of a worker pool with that user's own
# Google login: $BIN, root:root 0755 in the root-owned $DIR, outside every agent's home — an agent that escaped its
# sandbox cannot replace it. agy's own self-update writes under the user's home and never changes $BIN.
# install: the vendor's release archive of the version of common/install/versions.json (agy, <version>-<build> of the
#   vendor's bucket) for this machine's architecture, checked against the sha512 pinned there (agy_sha512_amd64 |
#   _arm64) before anything is taken from it; its one member antigravity becomes $BIN in one rename, the archive stays
#   as $ARCHIVE (check compares the two). Nothing downloaded is run, the vendor's install script never. The pinned
#   build already in place stays as it is. Then the root command kd-agy (login, probe) on PATH, then check.
# check: $DIR a directory root:root 755, $ARCHIVE root:root 644 of the pinned sha512, $BIN a file root:root 755 that
#   is the archive's member, kd-agy linked; changes nothing; exit 1 with a line per problem.
set -euo pipefail
REPO=/opt/digipaddock
DIR=/opt/digipaddock-agy
BIN=$DIR/agy
ARCHIVE=$DIR/agy.tar.gz
MEMBER=antigravity
RELEASES=https://storage.googleapis.com/antigravity-public/antigravity-cli
USAGE="usage: agy_setup.sh install|check"

mode=${1:-}
case $mode in
  install|check) ;;
  *) echo "$USAGE" >&2; exit 2 ;;
esac
[ $# -eq 1 ] || { echo "$USAGE" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }
cd /
# shellcheck source=lib/naming.sh
. "$REPO/common/install/lib/naming.sh"
LINK=/usr/local/bin/$(kd_cmd kd-agy)

catalog() { /usr/bin/python3 -I "$REPO/common/kd/install_catalog.py" version "$1"; }
owner_mode() { stat -c '%U:%G %a %F' "$1" 2>/dev/null || true; }
sha() { sha512sum "$1" 2>/dev/null | cut -d' ' -f1 || true; }
# the archive's member is the binary: compared byte for byte, never run
same_member() { tar -xzOf "$1" "$MEMBER" 2>/dev/null | cmp -s - "$2"; }

# The pinned build of this machine: $version, $key (the architecture of versions.json), $path (the vendor's
# directory and file of the glibc build) and $want (the archive's sha512).
pinned() {
  case $(uname -m) in
    x86_64) key=amd64 path=linux-x64/cli_linux_x64.tar.gz ;;
    aarch64) key=arm64 path=linux-arm/cli_linux_arm64.tar.gz ;;
    *) echo "agy: no pinned Antigravity CLI build for $(uname -m)" >&2; exit 1 ;;
  esac
  version=$(catalog agy)
  want=$(catalog "agy_sha512_$key")
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+-[0-9]+$ && $want =~ ^[0-9a-f]{128}$ ]] \
    || { echo "agy: versions.json pins no Antigravity CLI build for $key" >&2; exit 1; }
}

check() {
  local problems=()
  pinned
  [ "$(owner_mode "$DIR")" = "root:root 755 directory" ] || problems+=("$DIR: must be a directory root:root 755")
  if [ "$(owner_mode "$ARCHIVE")" != "root:root 644 regular file" ]; then
    problems+=("$ARCHIVE: must be a file root:root 644 — agy_setup.sh install")
  elif [ "$(sha "$ARCHIVE")" != "$want" ]; then
    problems+=("$ARCHIVE: not Antigravity CLI $version of versions.json (sha512) — agy_setup.sh install")
  elif [ "$(owner_mode "$BIN")" != "root:root 755 regular file" ]; then
    problems+=("$BIN: must be a file root:root 755 — agy_setup.sh install")
  elif ! same_member "$ARCHIVE" "$BIN"; then
    problems+=("$BIN: not the $MEMBER of $ARCHIVE — agy_setup.sh install")
  fi
  [ "$(readlink "$LINK" 2>/dev/null || true)" = "$REPO/common/bin/kd-agy" ] \
    || problems+=("$LINK: must link to $REPO/common/bin/kd-agy — agy_setup.sh install")
  if [ ${#problems[@]} -gt 0 ]; then
    printf 'agy: %s\n' "${problems[@]}" >&2
    exit 1
  fi
  echo "agy: ok ($version)"
}

install_bin() {
  local tmp bin
  pinned
  [ ! -L "$DIR" ] || { echo "agy: $DIR is a link — remove it first" >&2; exit 1; }
  install -d -o root -g root -m 0755 "$DIR"
  if [ "$(owner_mode "$ARCHIVE")" = "root:root 644 regular file" ] && [ "$(sha "$ARCHIVE")" = "$want" ] \
      && [ "$(owner_mode "$BIN")" = "root:root 755 regular file" ] && same_member "$ARCHIVE" "$BIN"; then
    return 0
  fi
  # in $DIR itself: the renames stay on one filesystem, so a run sees the old binary or the new one
  tmp=$(mktemp -p "$DIR" .agy-archive.XXXXXX)
  bin=$(mktemp -p "$DIR" .agy.XXXXXX)
  trap 'rm -f "$tmp" "$bin"' EXIT
  if ! curl -fsSL --proto '=https' --retry 3 -o "$tmp" "$RELEASES/$version/$path"; then
    echo "agy: Antigravity CLI $version ($key): download failed" >&2
    exit 1
  fi
  if [ "$(sha "$tmp")" != "$want" ]; then
    echo "agy: Antigravity CLI $version ($key): the download's sha512 is not the one of versions.json" >&2
    exit 1
  fi
  # only the one member, to stdout: no path of the archive is written
  if ! tar -xzOf "$tmp" "$MEMBER" > "$bin" || [ ! -s "$bin" ]; then
    echo "agy: Antigravity CLI $version ($key): no $MEMBER in the archive" >&2
    exit 1
  fi
  chown root:root "$tmp" "$bin"
  chmod 0644 "$tmp"
  chmod 0755 "$bin"
  mv -fT "$tmp" "$ARCHIVE"
  mv -fT "$bin" "$BIN"
  trap - EXIT
}

case $mode in
  install)
    install_bin
    ln -sfn "$REPO/common/bin/kd-agy" "$LINK"
    check
    ;;
  check) check ;;
esac
