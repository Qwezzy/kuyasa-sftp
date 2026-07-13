# Entra ID Authentication — Kuyasa SFTP Transfer Service

Guide to protecting the operator dashboard and REST API with **Microsoft Entra ID** (Azure AD), including optional **B2B guest access** for Standard Bank staff.

## What this covers

| Layer | Mechanism |
|-------|-----------|
| Dashboard login | MSAL.js (browser) — users sign in with Microsoft |
| API authorization | FastAPI validates Entra **access tokens** (JWT, RS256) |
| Dev / migration | `AUTH_MODE=either` accepts Entra JWT **or** static bearer token |

**This does not replace SFTP.** Payroll files still move over SSH/SFTP to Standard Bank. Entra ID only controls who can operate the dashboard and API.

---

## Auth modes

Set `AUTH_MODE` in the environment:

| Mode | Behaviour |
|------|-----------|
| `static` (default) | Bearer token must match `KUYASA_API_SECRET` |
| `entra` | Only valid Entra access tokens accepted |
| `either` | Try Entra JWT first; fall back to static bearer |

Production recommendation: start with `either` during rollout, then switch to `entra` once all operators use Microsoft sign-in.

---

## Step 1 — Register the API application (Kuyasa tenant)

In [Microsoft Entra admin center](https://entra.microsoft.com) → **App registrations** → **New registration**:

| Setting | Value |
|---------|-------|
| Name | `Kuyasa H2H SFTP API` |
| Supported account types | **Single tenant** (Kuyasa only) for operators; see Step 5 for bank guests |
| Redirect URI | Web — `https://h2h.kuyasa.example.com` (and `http://localhost:5173` for local dashboard dev) |

After creation, note:

- **Application (client) ID** → `AZURE_AD_CLIENT_ID`
- **Directory (tenant) ID** → `AZURE_AD_TENANT_ID`

### Expose an API scope

1. **Expose an API** → Set Application ID URI: `api://<client-id>`
2. **Add a scope:**
   - Scope name: `access_as_user`
   - Who can consent: Admins and users
   - Display name: `Access Kuyasa H2H API as user`
3. **Add app roles** (optional but recommended):

| Role | Value | Description |
|------|-------|-------------|
| Operator | `H2H.Operator` | View dashboard, run connection tests |
| Admin | `H2H.Admin` | Full API access including key store |

### Authorize the dashboard SPA

Register a second app (or use the same app for SPA + API in smaller deployments):

**Option A — Separate SPA registration (recommended)**

| Setting | Value |
|---------|-------|
| Name | `Kuyasa H2H Dashboard` |
| Type | Single-page application |
| Redirect URI | `https://h2h.kuyasa.example.com` |

Under **API permissions** → Add permission → **Kuyasa H2H SFTP API** → `access_as_user`.

Use this SPA's client ID in the dashboard build (`VITE_AZURE_CLIENT_ID`).

**Option B — Same app registration**

Add platform **Single-page application** with redirect URIs on the API registration. Use the same `AZURE_AD_CLIENT_ID` everywhere.

---

## Step 2 — Configure the API server

Add to `/opt/kuyasa/.env` (see `deploy/azure/.env.production.example`):

```bash
AUTH_MODE=either
AZURE_AD_TENANT_ID=<kuyasa-tenant-guid>
AZURE_AD_CLIENT_ID=<api-app-client-id>
AZURE_AD_REQUIRED_ROLES=H2H.Operator
```

Restart the service:

```bash
sudo systemctl restart kuyasa-sftp
```

Verify public config (no secrets):

```bash
curl -s http://127.0.0.1:8000/api/v1/auth/config | jq
```

Expected:

```json
{
  "auth_mode": "either",
  "entra_enabled": true,
  "tenant_id": "<guid>",
  "client_id": "<guid>",
  "scope": "api://<guid>/access_as_user"
}
```

---

## Step 3 — Build the dashboard with Entra

Set Vite environment variables before `npm run build`:

```bash
# dashboard/.env.production
VITE_AZURE_CLIENT_ID=<spa-client-id>
VITE_AZURE_TENANT_ID=<kuyasa-tenant-guid>
VITE_AZURE_API_SCOPE=api://<api-client-id>/access_as_user
```

```bash
cd dashboard
npm ci
npm run build
```

The dashboard will:

1. Fetch `/api/v1/auth/config` on load
2. Show **Sign in with Microsoft** when Entra is enabled
3. Acquire an access token for the API scope and attach it to all requests
4. Fall back to manual bearer token entry when `auth_mode` is `static`

---

## Step 4 — Assign users and roles

1. Entra → **Enterprise applications** → `Kuyasa H2H SFTP API`
2. **Users and groups** → assign Kuyasa payroll / IT operators
3. If using app roles: **App roles** → assign `H2H.Operator` or `H2H.Admin`

Users without the required role receive HTTP 403 when `AZURE_AD_REQUIRED_ROLES` is set.

---

## Step 5 — Standard Bank B2B guest access (optional)

If Standard Bank staff need dashboard access without accounts in the Kuyasa tenant:

### 5.1 Enable B2B on the API registration

Change **Supported account types** to:

> Accounts in any organizational directory (Any Microsoft Entra ID tenant - Multitenant)

Or keep single-tenant and **invite guests** from Standard Bank via Entra B2B collaboration.

### 5.2 Allow the bank's tenant ID

When bank users authenticate, their token's `tid` claim is Standard Bank's tenant. Add it to the allow list:

```bash
AZURE_AD_ALLOWED_TENANT_IDS=<standard-bank-tenant-guid>
```

The API validates tokens from `AZURE_AD_TENANT_ID` **plus** any ID in `AZURE_AD_ALLOWED_TENANT_IDS`.

### 5.3 Invite bank guests

Entra → **Users** → **New guest user** → invite bank connectivity contact.

Assign app role `H2H.Operator` (read-only operations) — not `H2H.Admin` unless required.

### 5.4 Consent

Bank tenant admin may need to consent to the `access_as_user` permission on first login.

---

## Step 6 — Test authentication

### 6.1 Static bearer (dev)

```bash
curl -H "Authorization: Bearer <KUYASA_API_SECRET>" \
  http://127.0.0.1:8000/api/v1/dashboard
```

### 6.2 Entra token (production)

Acquire a token via the dashboard sign-in flow, then:

```bash
curl -H "Authorization: Bearer <entra-access-token>" \
  https://h2h.kuyasa.example.com/api/v1/dashboard
```

### 6.3 Failure cases

| HTTP | Cause |
|------|-------|
| 401 | Invalid/expired token or wrong audience |
| 403 | Tenant not in allow list, or missing app role |

---

## Implementation reference

| File | Purpose |
|------|---------|
| `app/config.py` | `AUTH_MODE`, `AZURE_AD_*` settings |
| `app/api/entra.py` | JWT validation against Microsoft JWKS |
| `app/api/auth.py` | `require_auth` dependency used by all routers |
| `app/api/routers/auth_router.py` | `GET /api/v1/auth/config` for the SPA |
| `dashboard/src/auth/msal.ts` | MSAL browser configuration |
| `dashboard/src/api/client.ts` | Attaches Entra or static token to requests |

### Token validation rules

- Signature verified via `https://login.microsoftonline.com/{tid}/discovery/v2.0/keys`
- Issuer: `https://login.microsoftonline.com/{tid}/v2.0`
- Audience: `AZURE_AD_CLIENT_ID` (API app registration)
- Tenant `tid` must be in the allow list
- Optional role check against `AZURE_AD_REQUIRED_ROLES`

---

## Security recommendations

1. **Production:** Set `AUTH_MODE=entra` and remove static token from operator workflows.
2. **Keep `KUYASA_API_SECRET`** only for break-glass automation (stored in Key Vault, not shared).
3. **Do not expose** the dashboard publicly without TLS and network restrictions.
4. **Audit:** Entra sign-in logs + application audit log (`/api/v1/audit`).
5. **Rotate** client secrets only if using confidential clients; SPA uses PKCE (no secret in browser).

---

## Local development

```bash
# Terminal 1 — API with static auth (default)
export KUYASA_KEY_PASSPHRASE=dev-passphrase
export KUYASA_API_SECRET=dev-api-token
python scripts/start.py

# Terminal 2 — dashboard dev server
cd dashboard && npm run dev
```

To test Entra locally:

```bash
export AUTH_MODE=either
export AZURE_AD_TENANT_ID=<guid>
export AZURE_AD_CLIENT_ID=<guid>
```

Add `http://localhost:5173` as a SPA redirect URI in Entra.

---

## Related documents

- [Azure deployment guide](./azure-deployment.md)
- [Standard Bank onboarding checklist](./standard-bank-onboarding-checklist.md)