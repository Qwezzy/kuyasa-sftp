#!/usr/bin/env bash
# Whitelist talking point: prints the static IP the Function egresses from.
set -euo pipefail
az network public-ip show -g rg-kuyasa-sftp-demo -n pip-kuyasa-egress --query ipAddress -o tsv
