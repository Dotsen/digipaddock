# The cabinet's Let's Encrypt certificate: whether certbot may ask for it. Source it.
#   kd_le_ready <host> [<letsencrypt dir>]  0 — the host's certificate is there, or certbot has an account at Let's
#                                           Encrypt to ask for it with; 1 — neither
#   kd_le_owner_step                        print the owner's step that makes the account (stderr)
# Accepting Let's Encrypt's terms is the owner's, never an installer's: without an account certbot --non-interactive
# refuses, and an installer never registers one with --agree-tos for him (KD-9513).
KD_LE_REGISTER="certbot register --agree-tos -m <your e-mail>"
kd_le_ready() {
  local dir=${2:-/etc/letsencrypt} regr
  [ -f "$dir/live/$1/fullchain.pem" ] && return 0
  # certbot's default server keeps its accounts here, one directory each
  for regr in "$dir"/accounts/acme-v02.api.letsencrypt.org/directory/*/regr.json; do
    [ -f "$regr" ] && return 0
  done
  return 1
}
kd_le_owner_step() {
  echo "certbot has no Let's Encrypt account: accepting Let's Encrypt's terms is the owner's step —" >&2
  echo "  $KD_LE_REGISTER" >&2
}
