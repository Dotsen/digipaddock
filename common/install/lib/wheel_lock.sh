# A venv's hash lock, made the way transcribe_setup.sh lock makes the transcription's (KD-9627). Source it.
#   kd_wheel_lock <venv> <work> <arch>... [-- <pip download options>]
#     prints the lock of everything the scratch <venv> holds (pip itself left out; setuptools and wheel locked if
#     there): every "name==version" with the sha256 of its wheels for each <arch> (x86_64, aarch64), for the venv's
#     Python, glibc from manylinux2014 up to Ubuntu 24.04's. <work> is the caller's scratch folder. A requirement
#     without its wheel fails it: the lock is all or nothing. pip's own output goes to stderr.
KD_WHEEL_LOCK_PY=$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." >/dev/null && pwd -P)/kd/transcribe_lock.py
kd_wheel_lock() {
  local venv=$1 work=$2 arches=() py arch glibc platforms
  shift 2
  while [ $# -gt 0 ] && [ "$1" != -- ]; do arches+=("$1"); shift; done
  [ $# -eq 0 ] || shift
  [ ${#arches[@]} -gt 0 ] || { echo "kd_wheel_lock: no machine" >&2; return 2; }
  "$venv/bin/pip" freeze --all --disable-pip-version-check | { grep -v -i '^pip==' || true; } | sort > "$work/frozen.txt"
  py=$("$venv/bin/python" -I -c 'import sys; print("%d%d" % sys.version_info[:2])')
  for arch in "${arches[@]}"; do
    platforms=(--platform "manylinux2014_$arch")
    for glibc in $(seq 17 39); do platforms+=(--platform "manylinux_2_${glibc}_$arch"); done
    "$venv/bin/pip" download --disable-pip-version-check --no-input -q --no-deps --only-binary=:all: \
      --python-version "$py" --implementation cp --abi "cp$py" "${platforms[@]}" "$@" \
      -d "$work/wheels" -r "$work/frozen.txt" >&2 || return 1
  done
  "$venv/bin/python" -I "$KD_WHEEL_LOCK_PY" "$work/frozen.txt" "$work/wheels"
}
