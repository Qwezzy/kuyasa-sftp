#!/usr/bin/env bash
# Simulates the BANK responding: PGP-encrypts an ACK file with KUYASA's public
# key and places it in the simulator's Inbox/ — poll_responses will fetch,
# decrypt and land it in the staging 'inbox' container.
set -euo pipefail
SUFFIX=$(cat .suffix); ST_BANK="stbanksim${SUFFIX}"
export GNUPGHOME="$(pwd)/keys/gnupg"
FN="ACK_$(date +%Y%m%d_%H%M%S).txt"
echo "ACCEPTED | $(date -u +%FT%TZ) | payroll file processed by H2H simulator | status=OK" > "/tmp/$FN"
gpg --batch --yes --trust-model always -r "Kuyasa Payroll" -o "/tmp/$FN.pgp" --encrypt "/tmp/$FN"
az storage blob upload --account-name "$ST_BANK" -c h2h -n "Inbox/$FN.pgp" \
  -f "/tmp/$FN.pgp" --auth-mode login --overwrite -o none
echo "Placed encrypted $FN.pgp in the simulator's Inbox/. Within ~1 min the decrypted"
echo "plaintext should appear in the staging 'inbox' container."
