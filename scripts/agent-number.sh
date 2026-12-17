#!/bin/sh
# Give the agent its own WhatsApp number (ASSISTANT_CHANNEL=number). Guide: docs/GUIDE_HE.md.
#
#   ./scripts/agent-number.sh
#
# Asks for your number and the agent's number, updates .env (the old one is kept as
# .env.before-agent-number), restarts the containers and shows the QR code. Scan it with the
# AGENT's phone: WhatsApp > Settings > Linked devices > Link a device. Ctrl+C closes the QR view;
# the agent keeps running. Your own WhatsApp link is not touched.
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] || { echo ".env not found in $PWD - run this inside the agent's folder" >&2; exit 1; }

digits() {  # "050-123 4567" / "+972 50 1234567" -> 972501234567
  d=$(printf '%s' "$1" | tr -cd '0-9')
  case "$d" in 0*) d="972${d#0}" ;; esac
  printf '%s' "$d"
}

ask() {
  printf '%s' "$1" >&2
  read -r answer
  n=$(digits "$answer")
  case "${#n}" in
    11|12|13) printf '%s' "$n" ;;
    *) echo "That does not look like a phone number: $answer" >&2; exit 1 ;;
  esac
}

setkey() {  # KEY VALUE: replace the KEY= line, or add one at the end
  if grep -q "^$1=" .env; then
    sed -i.tmp "s|^$1=.*|$1=$2|" .env && rm -f .env.tmp
  else
    [ -z "$(tail -c1 .env)" ] || echo >> .env
    printf '%s=%s\n' "$1" "$2" >> .env
  fi
}

OWNER=$(ask "Your own WhatsApp number (for example 050-1234567): ")
AGENT=$(ask "The AGENT's number - the second SIM, not yours: ")
[ "$OWNER" != "$AGENT" ] || { echo "The two numbers must be different." >&2; exit 1; }

[ -e .env.before-agent-number ] || { cp .env .env.before-agent-number && chmod 600 .env.before-agent-number; }
setkey ASSISTANT_CHANNEL number
setkey OWNER_PHONE "$OWNER"
setkey WA_ASSISTANT_PHONE "$AGENT"
profiles=$(grep "^COMPOSE_PROFILES=" .env | tail -n 1 | cut -d= -f2-)
case ",$profiles," in
  *,assistant,*) ;;
  ,,) setkey COMPOSE_PROFILES assistant ;;
  *) setkey COMPOSE_PROFILES "$profiles,assistant" ;;
esac

echo "Saved: you = $OWNER, agent = $AGENT (old settings: .env.before-agent-number)"
echo "Starting... (the first build can take a few minutes)"
docker compose up -d --build
echo
echo "Scan the QR code below with the AGENT's phone: WhatsApp > Settings > Linked devices > Link a device."
echo "When it says connected, press Ctrl+C. Then save the agent's number in your phone and send it: תפריט"
echo
docker compose logs -f --tail 60 assistant-bridge
