#!/bin/sh
# Move the agent (data + WhatsApp session) from one machine to another without
# a new QR scan and without losing history, permissions, tasks or settings.
#
#   On the OLD machine (e.g. the Mac):   ./scripts/move-data.sh export
#       -> stops the containers and writes chief-data.tgz (private data, mode 600)
#   Copy the whole project folder (it includes .env, secrets/ and chief-data.tgz)
#   to the NEW machine, then there:      ./scripts/move-data.sh import
#       -> restores the data volume; then: docker compose up -d --build
#
# IMPORTANT: never run the old copy again after exporting. Two machines using the
# same linked-device session at once make WhatsApp log the device out.
set -eu
cd "$(dirname "$0")/.."
VOLUME="whatsapp-chief_chief-data"
ARCHIVE="chief-data.tgz"

case "${1:-}" in
  export)
    docker compose stop
    umask 077
    # streamed through stdout: no folder sharing between Docker and the host is needed
    docker run --rm -v "$VOLUME":/data:ro alpine tar czf - -C /data . > "$ARCHIVE"
    chmod 600 "$ARCHIVE"
    [ -s secrets/session_encryption_key ] || { echo "secrets/session_encryption_key is missing - the session cannot move without it" >&2; exit 1; }
    echo "Wrote $ARCHIVE. The containers here are stopped - do not start them again on this machine."
    echo "Copy this whole folder (with .env, secrets/ and $ARCHIVE) to the new machine and run: ./scripts/move-data.sh import"
    ;;
  import)
    [ -s "$ARCHIVE" ] || { echo "$ARCHIVE not found in $PWD" >&2; exit 1; }
    [ -s .env ] && [ -s secrets/session_encryption_key ] || { echo ".env and secrets/ must be copied too" >&2; exit 1; }
    if docker volume inspect "$VOLUME" >/dev/null 2>&1; then
      if [ -n "$(docker run --rm -v "$VOLUME":/data alpine ls -A /data)" ]; then
        echo "Volume $VOLUME already has data here - refusing to overwrite it." >&2
        exit 1
      fi
    else
      docker volume create "$VOLUME" >/dev/null
    fi
    docker run --rm -i -v "$VOLUME":/data alpine tar xzpf - -C /data < "$ARCHIVE"
    chmod 700 secrets
    chmod 444 secrets/bridge_api_token secrets/approval_signing_key secrets/session_encryption_key
    echo "Restored. Now run: docker compose up -d --build   (then: docker compose ps)"
    echo "After it works, delete $ARCHIVE from both machines (it contains your messages)."
    ;;
  *)
    echo "usage: $0 export|import" >&2
    exit 2
    ;;
esac
