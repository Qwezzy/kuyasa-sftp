# Kuyasa ↔ Postbank SFTP Demo — Runbook

Flatela (PTY) LTD t/a Khemo IT Solutions · Azure build per Solution Architecture v3

Everything in this kit builds the production design one-for-one, with one substitution:
a **bank simulator** (Azure Blob Storage with its native SFTP endpoint) stands in for
Standard Bank H2H. Cutover to the real endpoint later is **config-only** (host, port
5022, their keys, their fingerprint).

---

## 1. Prerequisites (once)

- Azure CLI ≥ 2.60 — `az login` into the new demo tenant, `az account show` to confirm
- `ssh-keygen`, `gpg`, `zip` on your machine (all standard on macOS/Linux/WSL)
- Owner or Contributor + User Access Administrator on the subscription
  (the script creates role assignments for the Function's managed identity)

## 2. Deploy (~10–15 min)

```bash
bash deploy.sh
```

The script is idempotent — safe to re-run if a step fails. It prints and saves
`demo_environment.txt` with every name, the **static egress IP**, and the pinned
host-key fingerprint. Keys land in `./keys` (git-ignore this folder).

> Note: `bank_pgp_private.asc` exists in `./keys` **only because this is a demo**
> (we play both parties). In production the bank never shares that key — call this
> out to Kuyasa, it's a good security talking point.

## 3. Demo script (15 min, in this order)

**Beat 1 — the pipe is invisible until a file arrives.**
Open the Function App → Application Insights → Live metrics in one browser tab, and
the two storage accounts (staging + simulator) in two more.

**Beat 2 — outbound leg.**
```bash
bash send_test_payroll.sh
```
Within a minute, show:
1. `outbox` is empty again; the original sits in `archive` (audit copy)
2. the simulator's `h2h/Outbox/` holds `SALARY_....csv.pgp`
3. **open the .pgp blob** — unreadable ciphertext. "This is all the bank's network
   ever sees, and all anyone sees if storage were breached."

**Beat 3 — return leg.**
```bash
bash send_test_ack.sh
```
Within a minute the decrypted `ACK_....txt` appears in the staging `inbox`.
Open it — plaintext, automatically decrypted, no human touched a key.

**Beat 4 — the whitelist moment.**
```bash
bash show_egress_ip.sh
```
"Every connection to the bank leaves from this one fixed IP. This is the address
we hand Standard Bank for whitelisting — Test and Prod each get their own."

**Beat 5 — trust and failure.**
- Key Vault → Secrets: show the four secrets; explain the Function reads them at
  runtime under its managed identity — no keys in code, config or laptops.
- Show the pinned `sftp-host-fingerprint` secret and the code path that refuses
  the connection on mismatch (anti-MITM).
- App Insights → Logs: `traces | order by timestamp desc` shows every transfer.

**Beat 6 — cutover slide.**
Simulator → `h2htest.standardbank.co.za:5022`; swap in the bank's SFTP user, real
PGP public key, and verified host fingerprint; hand the static IP to Afrouz Rahim.
Sequence before the month-end freeze (21st → ~4th).

## 4. Costs & teardown

The NAT Gateway + static IP are the main always-on meters (~R500–900/mo total).
When the demo cycle is done:

```bash
bash deploy.sh --teardown     # deletes the resource group
rm -rf keys .suffix           # destroy demo key material separately
```

## 5. Production deltas (keep visible in the deck)

| Demo | Production |
|---|---|
| Simulator on port 22 | H2H endpoint on **port 5022** |
| We hold both PGP keys | Bank holds theirs; fingerprint-verified key exchange |
| Self-generated SSH key | Key exchange per H2H info sheet; SB provides user IDs |
| 1-min timers | Schedule per file frequency agreed on info sheet |
| LRS storage | ZRS/GRS per DR requirement; CMK if required |
| Single subscription | Kuyasa-owned subscription under the new M365 tenant |
