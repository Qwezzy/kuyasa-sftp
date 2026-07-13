# Kuyasa SFTP Transfer Service

Secure host-to-host (H2H) payroll file exchange with Standard Bank and other SFTP counterparties.

## Quick start (local)

```bash
pip install -e .
export KUYASA_KEY_PASSPHRASE=dev-passphrase
export KUYASA_API_SECRET=dev-api-token
python scripts/start.py
```

Open http://127.0.0.1:8000 and paste the API token shown in the terminal.

## Vercel (demo / UI testing)

This repo includes a Vercel serverless adapter for **dashboard and API smoke testing**.

**Limitations on Vercel:** no background scheduler, ephemeral `/tmp` database, SFTP cron jobs and persistent archives are not suitable for production bank H2H. Use [Azure deployment](docs/azure-deployment.md) for production.

Required Vercel environment variables:

| Variable | Example |
|----------|---------|
| `KUYASA_KEY_PASSPHRASE` | strong random passphrase |
| `KUYASA_API_SECRET` | demo API token for dashboard login |

## Documentation

- [Azure deployment](docs/azure-deployment.md)
- [Entra ID authentication](docs/entra-id-auth.md)
- [Standard Bank onboarding checklist](docs/standard-bank-onboarding-checklist.md)

## Tests

```bash
pytest
```