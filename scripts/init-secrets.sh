#!/bin/sh
# Generate the three local secrets (never commit them). Existing files are kept.
set -eu
dir="${1:-./secrets}"
umask 077
mkdir -p "$dir"
gen() {
  if [ -s "$dir/$1" ]; then echo "keeping $dir/$1"; return; fi
  openssl rand -base64 "$2" | tr -d '\n' > "$dir/$1"
  echo "wrote $dir/$1"
}
gen bridge_api_token 36
gen approval_signing_key 32
gen session_encryption_key 32
# The directory (0700) protects the files on the host. The files themselves are
# world-readable so the containers (uid 10001) can read the bind-mounted secrets.
chmod 700 "$dir"
chmod 444 "$dir"/bridge_api_token "$dir"/approval_signing_key "$dir"/session_encryption_key
echo "Back up $dir/session_encryption_key: without it the WhatsApp session cannot be decrypted (you would re-link with a QR code)."
