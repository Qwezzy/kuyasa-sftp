# Standard Bank H2H Onboarding Checklist

Use this checklist before submitting the H2H onboarding sheet to Standard Bank. Fields align with `OnboardingExporter` in `app/services/onboarding_exporter.py` and the seeded Standard Bank profiles in `app/seed_data.py`.

Export the completed sheet from the dashboard or API:

```
GET /api/v1/onboarding/{profile_id}/export
```

Profile IDs (seed defaults):

| Environment | Profile ID | Hostname |
|-------------|------------|----------|
| Test | `11111111-1111-4111-8111-111111111101` | `h2htest.standardbank.co.za` |
| Production | `11111111-1111-4111-8111-111111111102` | `h2h.standardbank.co.za` |

---

## Phase 1 — Internal preparation (Kuyasa)

Complete these before contacting the bank.

### Azure / infrastructure

- [ ] Azure VM or container deployed (see [azure-deployment.md](./azure-deployment.md))
- [ ] **Static egress IP** provisioned and documented
- [ ] Outbound TCP 22 allowed to Standard Bank hosts
- [ ] PostgreSQL and Key Vault configured for production
- [ ] Service running and `/health` returns OK

### SSH keys

- [ ] Production Ed25519 (or bank-approved) key pair generated
- [ ] Private key imported into Key Store (encrypted at rest)
- [ ] Public key exported and ready for bank submission
- [ ] Dev/seed keys **not** used in production
- [ ] Key rotation procedure documented

### H2H profile configuration

- [ ] Test profile hostname: `h2htest.standardbank.co.za`
- [ ] Prod profile hostname: `h2h.standardbank.co.za`
- [ ] Port: `22`
- [ ] `h2h_user_id` received from Standard Bank (test and prod may differ)
- [ ] Remote push directory confirmed with bank (seed default: `/Outbox`)
- [ ] Remote pull directory confirmed with bank (seed default: `/Inbox`)
- [ ] Host key fingerprint verified against bank documentation
- [ ] Transfer mode confirmed (`PUSH_PUSH` for bidirectional)
- [ ] Compression setting agreed (`GZIP` if enabled)
- [ ] Cron schedule aligned with payroll cut-off times

---

## Phase 2 — Mandatory onboarding fields

The exporter **blocks PDF/XLSX export** until all mandatory fields are populated.

| # | Field key | System config / source | Status | Value |
|---|-----------|------------------------|--------|-------|
| 1 | `customer_project_name` | Auto: `{bank_name} H2H` | ☐ | |
| 2 | `h2h_user_id` | H2H profile | ☐ | |
| 3 | `egress_ip_test` | System config `egress_ips_test` | ☐ | |
| 4 | `egress_ip_prod` | System config `egress_ips_prod` | ☐ | |
| 5 | `ssh_public_key` | Key Store export for profile | ☐ | |
| 6 | `designated_person` | System config `contact_designated` | ☐ | |
| 7 | `project_manager` | System config `contact_pm` | ☐ | |
| 8 | `tech_contact_connectivity` | System config `contact_connectivity` | ☐ | |
| 9 | `distribution_list_email` | System config `distribution_email` | ☐ | |

### How to populate system config

Via API:

```bash
curl -X PUT "https://<host>/api/v1/system/config/egress_ips_test" \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"value": "\"<STATIC_IP>\"", "updated_by": "onboarding"}'
```

Note: values are JSON-encoded strings in the database (e.g. `"\"203.0.113.10\""`).

Or update via the dashboard System Config panel.

---

## Phase 3 — Recommended additional fields

Included in the export but not mandatory. Banks often request these.

| Field key | System config key | Status | Value |
|-----------|-------------------|--------|-------|
| `customer_id` | `customer_id` | ☐ | |
| `tech_contact_development` | `contact_dev` | ☐ | |
| `tech_contact_test_analyst` | `contact_test` | ☐ | |
| `max_transactions_per_file` | `max_transactions_per_file` | ☐ | |
| `file_frequency` | `file_frequency` | ☐ | |

### Auto-populated transport fields (verify accuracy)

| Field | Expected value | Status |
|-------|----------------|--------|
| `server_os` | `Windows` (update if running Linux in Azure) | ☐ |
| `sending_channel` | `Public` | ☐ |
| `receiving_channel` | `Public` | ☐ |
| `transport_protocol` | `SFTP (PUSH_PUSH)` or your mode | ☐ |
| `encryption` | `PGP (bank provides PGP public key)` | ☐ |
| `compression` | `GZIP` or `None` | ☐ |
| `hostname` | From profile | ☐ |
| `port` | `22` | ☐ |
| `remote_push_dir` | From profile | ☐ |
| `remote_pull_dir` | From profile | ☐ |

**Action if on Linux Azure VM:** Update `server_os` in the exporter or confirm with Standard Bank whether Linux is acceptable for the onboarding form.

---

## Phase 4 — Pre-submission validation

Run these checks in order.

### 4.1 Export readiness

```bash
curl -o onboarding-test.pdf "https://<host>/api/v1/onboarding/11111111-1111-4111-8111-111111111101/export?format=pdf" \
  -H "Authorization: Bearer <token>"
```

- [ ] Export succeeds (no `MissingOnboardingFieldsError`)
- [ ] PDF and XLSX reviewed by project manager
- [ ] SSH public key in export matches key submitted to bank

### 4.2 IP verification

```bash
curl "https://<host>/api/v1/system/ip-config" -H "Authorization: Bearer <token>"
```

- [ ] `observed_ip` matches `egress_ips_test` (on test environment)
- [ ] `ip_mismatch_warning` is `false`

### 4.3 Connection test (test environment)

```bash
curl -X POST "https://<host>/api/v1/system/connection-test/11111111-1111-4111-8111-111111111101" \
  -H "Authorization: Bearer <token>"
```

- [ ] `success: true`
- [ ] `fingerprint_matched: true`
- [ ] Latency acceptable (< 2000 ms typical)

### 4.4 Test file transfer (after bank activates)

- [ ] Push test payroll file to `/Outbox`
- [ ] Bank acknowledges receipt
- [ ] Pull test response file from `/Inbox`
- [ ] Audit log entries recorded for each transfer
- [ ] File archived locally after successful push

---

## Phase 5 — Submission to Standard Bank

### Documents to submit

- [ ] H2H Onboarding Information Sheet (PDF from exporter)
- [ ] H2H Onboarding data (XLSX from exporter)
- [ ] SSH public key (if requested separately)
- [ ] Signed connectivity / security questionnaire (if provided by bank)

### Contacts to include

| Role | Config key | Name / team | Email / phone |
|------|------------|-------------|---------------|
| Designated person | `contact_designated` | | |
| Project manager | `contact_pm` | | |
| Connectivity | `contact_connectivity` | | |
| Development | `contact_dev` | | |
| Test analyst | `contact_test` | | |
| Distribution list | `distribution_email` | | |

---

## Phase 6 — Post-activation (production)

Complete after Standard Bank confirms test environment is live.

- [ ] Repeat connection test on **production** profile (`11111111-1111-4111-8111-111111111102`)
- [ ] Update `egress_ips_prod` if prod uses a different IP
- [ ] Export production onboarding sheet
- [ ] Freeze windows reviewed for month-end / year-end payroll
- [ ] Alert email (`alert_email` on profile) set to operations team
- [ ] SMTP notification service configured
- [ ] Runbook documented for failed transfers and re-queue
- [ ] Audit log retention set to 7 years (`audit_retention_years`)

---

## Quick reference — system config keys

| Key | Purpose |
|-----|---------|
| `customer_id` | Kuyasa customer reference for bank |
| `egress_ips_test` | Outbound IP for test environment |
| `egress_ips_prod` | Outbound IP for production |
| `contact_designated` | Primary H2H contact |
| `contact_pm` | Project manager |
| `contact_connectivity` | Network / firewall contact |
| `contact_dev` | Development contact |
| `contact_test` | UAT / test analyst |
| `distribution_email` | Alert distribution list |
| `max_transactions_per_file` | Volume limit per file |
| `file_frequency` | e.g. Daily, Weekly |
| `audit_retention_years` | Audit log retention (default 7) |

---

## Sign-off

| Role | Name | Date | Signature |
|------|------|------|-----------|
| Project manager | | | |
| IT connectivity | | | |
| Payroll operations | | | |
| Information security | | | |

---

## Related documents

- [Azure deployment guide](./azure-deployment.md)
- [Entra ID authentication](./entra-id-auth.md)