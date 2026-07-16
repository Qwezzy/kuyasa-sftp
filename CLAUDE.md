# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A demo of the Kuyasa ↔ Postbank (Standard Bank H2H) secure payroll file transfer, built on Azure. It mirrors the production design one-for-one except a **bank simulator** (Azure Blob Storage with native SFTP) stands in for the real Standard Bank H2H endpoint. Cutover to production is config-only (host `h2htest.standardbank.co.za`, port 5022, the bank's keys/fingerprint). See `README_DEMO.md` for the full demo runbook and the demo-vs-production deltas table.

## Commands

All scripts are bash — run from the repo root (macOS/Linux/WSL; requires `az` CLI logged in, `ssh-keygen`, `gpg`, `zip`).

```bash
bash deploy.sh              # deploy everything (~10-15 min, idempotent, safe to re-run)
bash deploy.sh --teardown   # delete the resource group (keys in ./keys NOT deleted)

bash send_test_payroll.sh   # drop a fake salary CSV into staging outbox (outbound leg)
bash send_test_ack.sh       # simulate bank response: encrypted ACK into simulator Inbox/
bash show_egress_ip.sh      # print the static egress IP (bank whitelist talking point)
```

There are no tests or linters. Function code changes are deployed by re-running `deploy.sh` (step 7 zips `function_app/` and pushes via `az functionapp deployment source config-zip`).

## Architecture

Two halves: `deploy.sh` provisions Azure infrastructure; `function_app/function_app.py` is the runtime (Python 3.11 Azure Functions, Flex Consumption, VNet-integrated).

**Data flow — two timer-triggered functions (every 1 min):**
- `push_payroll`: staging `outbox` container → PGP-encrypt with the bank's public key → SFTP upload to bank `/Outbox` → plaintext original moved to `archive` container.
- `poll_responses`: list bank `/Inbox` over SFTP → download → PGP-decrypt with Kuyasa's private key → land plaintext in staging `inbox` container → delete remote file. Decrypt failures land as `UNDECRYPTED_<name>` for inspection rather than being dropped.

**Infrastructure (all names carry a random suffix stored in `.suffix`, generated once per checkout for globally-unique storage names):**
- VNet + NAT Gateway + static public IP — all Function egress leaves from one fixed IP (what gets handed to the bank for whitelisting).
- Staging storage `stkuyasapay<suffix>` with `outbox`/`inbox`/`archive` containers.
- Bank simulator `stbanksim<suffix>` — SFTP-enabled blob storage, container `h2h` with `Outbox/`/`Inbox/` folders.
- Key Vault `kv-kuyasa-<suffix>` holding four secrets: `sftp-private-key`, `kuyasa-pgp-private`, `bank-pgp-public`, `sftp-host-fingerprint`.
- Function App `func-kuyasa-sftp-<suffix>` with a managed identity granted Key Vault Secrets User + Storage Blob Data Contributor.

**Security posture (deliberate, do not weaken):**
- No secrets in code or app settings — everything is fetched at runtime from Key Vault via `DefaultAzureCredential` (managed identity).
- SFTP host key is **pinned**: `_sftp_connect` compares the server's SHA256 fingerprint against the `sftp-host-fingerprint` Key Vault secret and refuses the connection on mismatch (anti-MITM). Never replace this with paramiko's `AutoAddPolicy`.
- PGP is end-to-end at the application layer, on top of Azure encryption-at-rest.

**Demo-only concession:** `./keys` contains *both* PGP key pairs (including `bank_pgp_private.asc`) because the demo plays both parties. In production the bank never shares its private key. `./keys` and `.suffix` must never be committed.

## Configuration

Function App settings set by `deploy.sh` step 6: `KEY_VAULT_URL`, `SFTP_HOST`, `SFTP_PORT`, `SFTP_USERNAME`, `REMOTE_OUTBOX`, `REMOTE_INBOX`, `PAYROLL_STORAGE_URL`. Production cutover means changing only these (plus the Key Vault secrets) — no code changes.

`deploy.sh` writes `demo_environment.txt` with every resource name, the static egress IP, and the pinned fingerprint.
