#!/usr/bin/env bash
# ============================================================================
# Kuyasa <-> Postbank SFTP demo — one-shot Azure deployment
# Flatela (PTY) LTD t/a Khemo IT Solutions
#
# Builds: VNet + NAT Gateway (static egress IP), staging Storage, Key Vault,
#         Flex Consumption Function App (VNet-integrated), and a "bank
#         simulator" (Blob Storage with native SFTP enabled).
#
# Prereqs: az CLI (logged in to the correct tenant), ssh-keygen, gpg,
#          python3. Run from the repo root (same folder as this script).
# Usage:   bash deploy.sh            # deploy everything
#          bash deploy.sh --teardown # delete the whole resource group
# ============================================================================
set -euo pipefail

# Git Bash on Windows: az lives outside the MSYS PATH until the terminal restarts
command -v az >/dev/null 2>&1 || export PATH="$PATH:/c/Program Files/Microsoft SDKs/Azure/CLI2/wbin"
# Git Bash mangles /subscriptions/... args into Windows paths — disable path conversion
export MSYS_NO_PATHCONV=1

# ----------------------------- parameters ----------------------------------
LOCATION="southafricanorth"
RG="rg-kuyasa-sftp-demo"
SUFFIX_FILE=".suffix"
# storage names must be globally unique -> stable random suffix per checkout
# finite read (dd | md5sum) — an infinite tr </dev/urandom | head dies of SIGPIPE under pipefail
if [[ -f "$SUFFIX_FILE" ]]; then SUFFIX=$(cat "$SUFFIX_FILE"); else SUFFIX=$(dd if=/dev/urandom bs=32 count=1 2>/dev/null | md5sum | cut -c1-5); echo "$SUFFIX" > "$SUFFIX_FILE"; fi

VNET="vnet-kuyasa";        SUBNET="snet-functions"
PIP="pip-kuyasa-egress";   NATGW="nat-kuyasa"
ST_PAYROLL="stkuyasapay${SUFFIX}"     # Kuyasa staging storage
ST_FUNC="stkuyasafn${SUFFIX}"         # Function runtime storage
ST_BANK="stbanksim${SUFFIX}"          # bank simulator (SFTP-enabled)
KV="kv-kuyasa-${SUFFIX}"
FUNCAPP="func-kuyasa-sftp-${SUFFIX}"
SFTP_LOCAL_USER="kuyasauser"
BANK_CONTAINER="h2h"

if [[ "${1:-}" == "--teardown" ]]; then
  echo ">> Deleting resource group $RG (all demo resources)..."
  az group delete -n "$RG" --yes --no-wait
  echo ">> Teardown initiated. Key material in ./keys is NOT deleted — remove manually if done."
  exit 0
fi

echo "============================================================"
echo " Deploying Kuyasa SFTP demo   (suffix: $SUFFIX)"
echo "============================================================"
az account show --query "{subscription:name, tenant:tenantId}" -o table

# ----------------------------- 0. resource group ---------------------------
az group create -n "$RG" -l "$LOCATION" -o none
echo "[0/8] Resource group ready: $RG"

# ----------------------------- 1. network + static IP ----------------------
az network vnet create -g "$RG" -n "$VNET" --address-prefix 10.10.0.0/16 \
  --subnet-name "$SUBNET" --subnet-prefix 10.10.1.0/24 -o none
# Flex Consumption requires subnet delegation
az network vnet subnet update -g "$RG" --vnet-name "$VNET" -n "$SUBNET" \
  --delegations Microsoft.App/environments -o none
az network public-ip create -g "$RG" -n "$PIP" --sku Standard --allocation-method Static -o none
az network nat gateway create -g "$RG" -n "$NATGW" --public-ip-addresses "$PIP" -o none
az network vnet subnet update -g "$RG" --vnet-name "$VNET" -n "$SUBNET" --nat-gateway "$NATGW" -o none
STATIC_IP=$(az network public-ip show -g "$RG" -n "$PIP" --query ipAddress -o tsv)
echo "[1/8] Static egress IP (the one you'd hand Standard Bank): $STATIC_IP"

# ----------------------------- 2. staging storage --------------------------
az storage account create -g "$RG" -n "$ST_PAYROLL" -l "$LOCATION" \
  --sku Standard_LRS --kind StorageV2 --min-tls-version TLS1_2 \
  --allow-blob-public-access false -o none
for c in outbox inbox archive; do
  az storage container create --account-name "$ST_PAYROLL" -n "$c" --auth-mode login -o none
done
echo "[2/8] Staging storage ready: $ST_PAYROLL (outbox/inbox/archive)"

# ----------------------------- 3. key material -----------------------------
mkdir -p keys && chmod 700 keys
if [[ ! -f keys/kuyasa_sftp_key ]]; then
  ssh-keygen -t rsa -b 4096 -f keys/kuyasa_sftp_key -N "" -C "kuyasa-sftp-demo" -q
fi
export GNUPGHOME="$(pwd)/keys/gnupg"; mkdir -p "$GNUPGHOME"; chmod 700 "$GNUPGHOME"
if ! gpg --list-keys "Kuyasa Payroll" >/dev/null 2>&1; then
  gpg --batch --quick-generate-key "Kuyasa Payroll <payroll@kuyasaauditors.co.za>" rsa4096 encrypt 2y
fi
if ! gpg --list-keys "Bank Simulator" >/dev/null 2>&1; then
  gpg --batch --quick-generate-key "Bank Simulator <h2h@demo.local>" rsa4096 encrypt 2y
fi
gpg --export-secret-keys --armor "Kuyasa Payroll"  > keys/kuyasa_pgp_private.asc
gpg --export --armor           "Kuyasa Payroll"  > keys/kuyasa_pgp_public.asc
gpg --export-secret-keys --armor "Bank Simulator" > keys/bank_pgp_private.asc   # demo only — in prod the bank keeps this
gpg --export --armor           "Bank Simulator"  > keys/bank_pgp_public.asc
echo "[3/8] SSH + PGP key material generated in ./keys"

# ----------------------------- 4. bank simulator ---------------------------
az storage account create -g "$RG" -n "$ST_BANK" -l "$LOCATION" \
  --sku Standard_LRS --kind StorageV2 --enable-hierarchical-namespace true \
  --enable-sftp true --min-tls-version TLS1_2 -o none
az storage container create --account-name "$ST_BANK" -n "$BANK_CONTAINER" --auth-mode login -o none
az storage account local-user create --account-name "$ST_BANK" -g "$RG" \
  -n "$SFTP_LOCAL_USER" --home-directory "$BANK_CONTAINER" \
  --permission-scope permissions=rcwdl service=blob resource-name="$BANK_CONTAINER" \
  --ssh-authorized-key key="$(cat keys/kuyasa_sftp_key.pub)" -o none
BANK_HOST="${ST_BANK}.blob.core.windows.net"
BANK_USER="${ST_BANK}.${SFTP_LOCAL_USER}"
# create Outbox/ and Inbox/ folders (placeholder blobs)
printf "" | az storage blob upload --account-name "$ST_BANK" -c "$BANK_CONTAINER" \
  -n "Outbox/.keep" --data @- --auth-mode login --overwrite -o none 2>/dev/null || true
printf "" | az storage blob upload --account-name "$ST_BANK" -c "$BANK_CONTAINER" \
  -n "Inbox/.keep"  --data @- --auth-mode login --overwrite -o none 2>/dev/null || true
# capture + pin the simulator's host key fingerprint (RSA)
HOSTKEY_FP=$(ssh-keyscan -t rsa -p 22 "$BANK_HOST" 2>/dev/null | ssh-keygen -lf - | awk '{print $2}')
echo "[4/8] Bank simulator ready: $BANK_HOST  (user: $BANK_USER, fingerprint: $HOSTKEY_FP)"

# ----------------------------- 5. key vault --------------------------------
# az keyvault create is not idempotent — skip if the vault already exists
az keyvault show -n "$KV" -g "$RG" >/dev/null 2>&1 || \
  az keyvault create -g "$RG" -n "$KV" -l "$LOCATION" --enable-rbac-authorization true -o none
ME=$(az ad signed-in-user show --query id -o tsv)
KV_ID=$(az keyvault show -n "$KV" --query id -o tsv)
az role assignment create --assignee "$ME" --role "Key Vault Secrets Officer" --scope "$KV_ID" -o none
sleep 20   # RBAC propagation
az keyvault secret set --vault-name "$KV" -n sftp-private-key      --file keys/kuyasa_sftp_key        -o none
az keyvault secret set --vault-name "$KV" -n kuyasa-pgp-private    --file keys/kuyasa_pgp_private.asc -o none
az keyvault secret set --vault-name "$KV" -n bank-pgp-public       --file keys/bank_pgp_public.asc    -o none
az keyvault secret set --vault-name "$KV" -n sftp-host-fingerprint --value "$HOSTKEY_FP"              -o none
echo "[5/8] Key Vault ready: $KV (4 secrets stored)"

# ----------------------------- 6. function app -----------------------------
az storage account create -g "$RG" -n "$ST_FUNC" -l "$LOCATION" --sku Standard_LRS -o none
az functionapp create -g "$RG" -n "$FUNCAPP" \
  --flexconsumption-location "$LOCATION" \
  --runtime python --runtime-version 3.11 \
  --storage-account "$ST_FUNC" --assign-identity -o none
az functionapp vnet-integration add -g "$RG" -n "$FUNCAPP" --vnet "$VNET" --subnet "$SUBNET" -o none

MI=$(az functionapp identity show -g "$RG" -n "$FUNCAPP" --query principalId -o tsv)
ST_PAYROLL_ID=$(az storage account show -n "$ST_PAYROLL" -g "$RG" --query id -o tsv)
az role assignment create --assignee "$MI" --role "Key Vault Secrets User"          --scope "$KV_ID" -o none
az role assignment create --assignee "$MI" --role "Storage Blob Data Contributor"   --scope "$ST_PAYROLL_ID" -o none

az functionapp config appsettings set -g "$RG" -n "$FUNCAPP" -o none --settings \
  KEY_VAULT_URL="https://${KV}.vault.azure.net" \
  SFTP_HOST="$BANK_HOST" \
  SFTP_PORT="22" \
  SFTP_USERNAME="$BANK_USER" \
  REMOTE_OUTBOX="Outbox" \
  REMOTE_INBOX="Inbox" \
  PAYROLL_STORAGE_URL="https://${ST_PAYROLL}.blob.core.windows.net"
echo "[6/8] Function app ready: $FUNCAPP (VNet-integrated, managed identity wired)"

# ----------------------------- 7. deploy code ------------------------------
rm -f functionapp.zip
if command -v zip >/dev/null 2>&1; then
  ( cd function_app && zip -qr ../functionapp.zip . )
else
  # Git Bash on Windows has no zip; Windows' bsdtar creates zip archives by extension
  ( cd function_app && /c/Windows/System32/tar.exe -a -cf ../functionapp.zip * )
fi
az functionapp deployment source config-zip -g "$RG" -n "$FUNCAPP" --src functionapp.zip -o none
echo "[7/8] Function code deployed"

# ----------------------------- 8. summary ----------------------------------
cat <<EOF > demo_environment.txt
Kuyasa SFTP demo environment
============================
Resource group        : $RG
Static egress IP      : $STATIC_IP        <-- whitelist talking point
Staging storage       : $ST_PAYROLL   (containers: outbox / inbox / archive)
Key Vault             : $KV
Function App          : $FUNCAPP  (push_payroll: outbox scan / poll_responses: Inbox poll, every 1 min)
Bank simulator host   : $BANK_HOST : 22   (prod will be h2htest.standardbank.co.za : 5022)
Bank simulator user   : $BANK_USER
Host key fingerprint  : $HOSTKEY_FP   (pinned in Key Vault)
Keys folder           : ./keys  (SSH pair + PGP pairs; bank_pgp_private.asc exists ONLY because this is a demo)
EOF
echo "[8/8] Done."
echo "============================================================"
cat demo_environment.txt
echo "Next: python3 send_test_payroll.py   (see README_DEMO.md)"
