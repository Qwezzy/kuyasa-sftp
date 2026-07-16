#!/usr/bin/env bash
# Drops a dummy salary file into the staging 'outbox' — the push_payroll
# function will pick it up within a minute, encrypt it, and SFTP it to the
# bank simulator's /Outbox. FAKE DATA ONLY.
set -euo pipefail
SUFFIX=$(cat .suffix); ST_PAYROLL="stkuyasapay${SUFFIX}"
FN="SALARY_$(date +%Y%m%d_%H%M%S).csv"
cat > "/tmp/$FN" <<CSV
EmployeeID,Name,Account,Amount,Reference
DEMO001,Test Employee One,000000001,12500.00,JUL26-PAYROLL
DEMO002,Test Employee Two,000000002,15750.00,JUL26-PAYROLL
DEMO003,Test Employee Three,000000003,9800.00,JUL26-PAYROLL
CSV
az storage blob upload --account-name "$ST_PAYROLL" -c outbox -n "$FN" \
  -f "/tmp/$FN" --auth-mode login --overwrite -o none
echo "Dropped $FN into outbox. Within ~1 min it should appear ENCRYPTED in the bank simulator's Outbox/,"
echo "and the plaintext original should move to 'archive'. Watch App Insights live metrics."
