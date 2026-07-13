# Azure Deployment Guide — Kuyasa SFTP Transfer Service

Step-by-step guide to deploy the Kuyasa SFTP Transfer Service on Azure for Standard Bank H2H production use.

## Architecture overview

```
┌─────────────────────────────────────────────────────────────────┐
│  Kuyasa Azure subscription (South Africa North recommended)      │
│                                                                  │
│  Resource group: rg-kuyasa-h2h-prod                              │
│                                                                  │
│  ┌──────────────┐  ┌──────────────────┐  ┌──────────────────┐  │
│  │ Linux VM     │  │ PostgreSQL       │  │ Key Vault        │  │
│  │ (or ACA)     │──│ Flexible Server  │  │ (secrets)        │  │
│  │              │  │                  │  │                  │  │
│  │ Kuyasa app   │  │ kuyasa_sftp DB   │  │ passphrase, API  │  │
│  │ + scheduler  │  │                  │  │ token, DB creds  │  │
│  └──────┬───────┘  └──────────────────┘  └──────────────────┘  │
│         │                                                        │
│         │  Static Standard SKU public IP (whitelisted at bank)   │
└─────────┼────────────────────────────────────────────────────────┘
          │ SFTP :22
          ▼
   h2htest.standardbank.co.za  (test)
   h2h.standardbank.co.za      (production)
```

**Recommended compute:** Azure Linux VM (Ubuntu 22.04 LTS) with a **Standard static public IP** assigned to the NIC. This is the simplest path for long-running APScheduler jobs, local archive/staging directories, and bank IP whitelisting.

**Alternative:** Azure Container Apps with a VNet integration + NAT Gateway for static egress. Use this if you already containerize the app.

---

## Prerequisites

| Item | Notes |
|------|-------|
| Azure subscription | Kuyasa tenant subscription with Contributor access |
| Domain / DNS (optional) | For HTTPS on the operator dashboard |
| Standard Bank H2H agreement | Test and prod `h2h_user_id` values from the bank |
| SSH key pair | Ed25519 or RSA — registered with Standard Bank |
| Python 3.11+ | On the VM or in the container image |
| Node.js 20+ | Build step only (React dashboard) |

---

## Step 1 — Create the resource group

```bash
az group create \
  --name rg-kuyasa-h2h-prod \
  --location southafricanorth
```

Use `southafricanorth` or your approved region. Confirm egress to Standard Bank endpoints is allowed from that region.

---

## Step 2 — Provision a static public IP

The bank whitelists your **outbound** IP. Create a dedicated static IP before the VM:

```bash
az network public-ip create \
  --resource-group rg-kuyasa-h2h-prod \
  --name pip-kuyasa-h2h-egress \
  --sku Standard \
  --allocation-method Static \
  --version IPv4

# Record the IP — you will submit it to Standard Bank
az network public-ip show \
  --resource-group rg-kuyasa-h2h-prod \
  --name pip-kuyasa-h2h-egress \
  --query ipAddress -o tsv
```

**Important:** If you later move to VNet + NAT Gateway, whitelist the **NAT Gateway** public IP instead, not the VM's ephemeral IP.

Update the app after provisioning:

```bash
# Via API or dashboard System Config
PUT /api/v1/system/config/egress_ips_test   → "<your-static-ip>"
PUT /api/v1/system/config/egress_ips_prod   → "<your-static-ip>"
```

Use separate IPs for test and prod if your network design requires it.

---

## Step 3 — Create the Linux VM

```bash
az vm create \
  --resource-group rg-kuyasa-h2h-prod \
  --name vm-kuyasa-h2h \
  --image Ubuntu2204 \
  --size Standard_D2s_v3 \
  --admin-username azureuser \
  --generate-ssh-keys \
  --public-ip-address pip-kuyasa-h2h-egress \
  --os-disk-size-gb 64

# Restrict inbound: SSH from your office/VPN only; no public SFTP inbound needed
az network nsg rule create \
  --resource-group rg-kuyasa-h2h-prod \
  --nsg-name vm-kuyasa-h2hNSG \
  --name AllowSSHFromOffice \
  --priority 1000 \
  --source-address-prefixes <YOUR_OFFICE_CIDR> \
  --destination-port-ranges 22 \
  --access Allow \
  --protocol Tcp
```

Open **outbound** TCP 22 to Standard Bank hosts (default allow on Azure NSGs).

---

## Step 4 — PostgreSQL Flexible Server

SQLite is fine for development. Production should use PostgreSQL (APScheduler job store + concurrent API access).

```bash
az postgres flexible-server create \
  --resource-group rg-kuyasa-h2h-prod \
  --name psql-kuyasa-h2h \
  --location southafricanorth \
  --sku-name Standard_B2s \
  --tier Burstable \
  --storage-size 32 \
  --version 16 \
  --admin-user kuyasaadmin \
  --admin-password '<strong-password>' \
  --public-access 0.0.0.0

az postgres flexible-server db create \
  --resource-group rg-kuyasa-h2h-prod \
  --server-name psql-kuyasa-h2h \
  --database-name kuyasa_sftp
```

Restrict firewall to the VM's private IP if using VNet integration, or to the VM's public IP temporarily during setup.

**Connection string:**

```
DATABASE_URL=postgresql+psycopg2://kuyasaadmin:<password>@psql-kuyasa-h2h.postgres.database.azure.com:5432/kuyasa_sftp?sslmode=require
```

Add `psycopg2-binary` to production dependencies if not already present.

---

## Step 5 — Azure Key Vault

```bash
az keyvault create \
  --resource-group rg-kuyasa-h2h-prod \
  --name kv-kuyasa-h2h \
  --location southafricanorth

az keyvault secret set --vault-name kv-kuyasa-h2h --name KuyasaKeyPassphrase --value '<strong-passphrase>'
az keyvault secret set --vault-name kv-kuyasa-h2h --name KuyasaApiSecret --value '<strong-api-token>'
az keyvault secret set --vault-name kv-kuyasa-h2h --name DatabaseUrl --value '<postgresql-url>'
```

Enable **managed identity** on the VM and grant `Key Vault Secrets User`:

```bash
az vm identity assign \
  --resource-group rg-kuyasa-h2h-prod \
  --name vm-kuyasa-h2h

# Grant access (replace <principal-id> from previous command)
az keyvault set-policy \
  --name kv-kuyasa-h2h \
  --object-id <vm-managed-identity-principal-id> \
  --secret-permissions get list
```

At runtime, either inject secrets via a startup script that reads Key Vault, or use Azure App Configuration / `az keyvault secret show` in systemd `ExecStartPre`.

---

## Step 6 — Install the application on the VM

SSH into the VM:

```bash
ssh azureuser@<vm-public-ip>
```

### 6.1 System packages

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3.11 python3.11-venv python3-pip git nginx
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs
```

### 6.2 Deploy code

```bash
sudo mkdir -p /opt/kuyasa
sudo chown azureuser:azureuser /opt/kuyasa
cd /opt/kuyasa
git clone <your-repo-url> .
# Or scp/rsync from your workstation
```

### 6.3 Python environment

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pip install psycopg2-binary   # PostgreSQL driver
```

### 6.4 Build the dashboard

```bash
cd dashboard
npm ci
npm run build
cd ..
# Output lands in app/static/ via vite.config.ts outDir
```

### 6.5 Create data directories

```bash
mkdir -p /opt/kuyasa/key_material /opt/kuyasa/archive /opt/kuyasa/staging
chmod 700 /opt/kuyasa/key_material
```

### 6.6 Environment file

Copy `deploy/azure/.env.production.example` to `/opt/kuyasa/.env` and fill in values:

```bash
cp deploy/azure/.env.production.example /opt/kuyasa/.env
chmod 600 /opt/kuyasa/.env
```

### 6.7 Database migration and seed

```bash
source .venv/bin/activate
export $(grep -v '^#' /opt/kuyasa/.env | xargs)

alembic upgrade head
python scripts/seed_db.py   # Dev/demo only — use real keys in prod
```

**Production:** Import real SSH keys via the Key Store API; do not use seed-generated keys.

---

## Step 7 — systemd service

```bash
sudo cp deploy/azure/kuyasa-sftp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable kuyasa-sftp
sudo systemctl start kuyasa-sftp
sudo systemctl status kuyasa-sftp
```

Verify:

```bash
curl -s http://127.0.0.1:8000/health
# {"status":"ok"}
```

---

## Step 8 — HTTPS for the operator dashboard (optional)

Use nginx as a reverse proxy with TLS. Restrict access to Kuyasa office/VPN CIDR or Azure AD–protected routes.

```nginx
# /etc/nginx/sites-available/kuyasa
server {
    listen 443 ssl;
    server_name h2h.kuyasa.example.com;

    ssl_certificate     /etc/ssl/certs/kuyasa.crt;
    ssl_certificate_key /etc/ssl/private/kuyasa.key;

    # Restrict to office/VPN
    allow 203.0.113.0/24;
    deny all;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

For Entra ID–protected login, see [entra-id-auth.md](./entra-id-auth.md).

---

## Step 9 — Verify bank connectivity

1. Open the dashboard → Connection Test for profile `Standard Bank (Test)`.
2. Or via API:

```bash
curl -X POST "https://h2h.kuyasa.example.com/api/v1/system/connection-test/11111111-1111-4111-8111-111111111101" \
  -H "Authorization: Bearer <token>"
```

3. Check IP alignment:

```bash
curl "https://h2h.kuyasa.example.com/api/v1/system/ip-config" \
  -H "Authorization: Bearer <token>"
```

`ip_mismatch_warning` must be `false` once the static IP is configured and whitelisted.

---

## Environment variables reference

| Variable | Required | Description |
|----------|----------|-------------|
| `KUYASA_KEY_PASSPHRASE` | **Yes** | Fernet master key derivation passphrase |
| `KUYASA_API_SECRET` | Prod | Static bearer token (dev/fallback; disable when using Entra-only) |
| `DATABASE_URL` | Prod | PostgreSQL connection string |
| `KEY_MATERIAL_DIR` | No | Default `key_material` |
| `ARCHIVE_DIR` | No | Default `archive` |
| `STAGING_DIR` | No | Default `staging` |
| `AZURE_AD_ENABLED` | No | `true` to require Entra JWT (see entra-id-auth.md) |
| `AZURE_AD_TENANT_ID` | If Entra | Kuyasa Entra tenant ID |
| `AZURE_AD_CLIENT_ID` | If Entra | App registration client ID (API audience) |
| `AZURE_AD_ALLOWED_TENANT_IDS` | No | Comma-separated extra tenants (e.g. Standard Bank B2B guests) |

---

## Container Apps alternative (summary)

If you prefer containers:

1. Build image: `docker build -t kuyasa-sftp:0.1.0 .`
2. Push to Azure Container Registry
3. Deploy Container App in a VNet with **NAT Gateway** (static egress IP)
4. Mount Azure Files for `archive/`, `staging/`, `key_material/`
5. Use PostgreSQL Flexible Server as above
6. Set env vars via Container App secrets

The bank still whitelists the **NAT Gateway public IP**, not the Container App internal address.

---

## Post-deployment checklist

- [ ] Static egress IP recorded and submitted to Standard Bank (test + prod)
- [ ] Real SSH keys imported; seed/dev keys removed
- [ ] `KUYASA_KEY_PASSPHRASE` and secrets in Key Vault, not in git
- [ ] PostgreSQL backups enabled (7-day minimum; align with audit retention)
- [ ] Connection test passes against `h2htest.standardbank.co.za`
- [ ] Onboarding sheet exported (see [standard-bank-onboarding-checklist.md](./standard-bank-onboarding-checklist.md))
- [ ] SMTP alerts configured for transfer failures
- [ ] Entra ID enabled for operator access (see [entra-id-auth.md](./entra-id-auth.md))
- [ ] Monitoring: Azure Monitor agent or health-check ping on `/health`

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| Connection timeout to bank | Egress IP not whitelisted | Submit IP via onboarding sheet; wait for bank activation |
| `ip_mismatch_warning: true` | Config IP ≠ actual egress | Update `egress_ips_*` or fix NAT/PIP assignment |
| Host key mismatch | Wrong fingerprint in profile | Update fingerprint from bank documentation |
| Auth failure on SFTP | Wrong `h2h_user_id` or key | Confirm bank registered your public key |
| Scheduler not firing | SQLite lock / wrong DB URL | Switch to PostgreSQL; check `systemctl status` |
| 401 on API | Token / Entra misconfiguration | See entra-id-auth.md |

---

## Related documents

- [Entra ID authentication](./entra-id-auth.md)
- [Standard Bank onboarding checklist](./standard-bank-onboarding-checklist.md)