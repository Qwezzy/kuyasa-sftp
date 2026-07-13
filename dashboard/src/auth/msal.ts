import {
  AccountInfo,
  Configuration,
  EventType,
  PublicClientApplication,
} from "@azure/msal-browser";

export type AuthConfig = {
  auth_mode: string;
  entra_enabled: boolean;
  tenant_id: string;
  client_id: string;
  scope: string;
};

const VITE_CLIENT = import.meta.env.VITE_AZURE_CLIENT_ID ?? "";
const VITE_TENANT = import.meta.env.VITE_AZURE_TENANT_ID ?? "";
const VITE_SCOPE = import.meta.env.VITE_AZURE_API_SCOPE ?? "";

let msalInstance: PublicClientApplication | null = null;
let activeConfig: AuthConfig | null = null;

export async function loadAuthConfig(): Promise<AuthConfig> {
  const res = await fetch("/api/v1/auth/config");
  if (!res.ok) {
    throw new Error("Failed to load auth config");
  }
  activeConfig = (await res.json()) as AuthConfig;
  return activeConfig;
}

export function getAuthConfig(): AuthConfig | null {
  return activeConfig;
}

function resolveClientId(config: AuthConfig): string {
  return VITE_CLIENT || config.client_id;
}

function resolveTenantId(config: AuthConfig): string {
  return VITE_TENANT || config.tenant_id;
}

function resolveScope(config: AuthConfig): string {
  return VITE_SCOPE || config.scope;
}

export async function getMsalInstance(
  config: AuthConfig,
): Promise<PublicClientApplication | null> {
  if (!config.entra_enabled) {
    return null;
  }

  const clientId = resolveClientId(config);
  const tenantId = resolveTenantId(config);
  if (!clientId || !tenantId) {
    return null;
  }

  if (!msalInstance) {
    const msalConfig: Configuration = {
      auth: {
        clientId,
        authority: `https://login.microsoftonline.com/${tenantId}`,
        redirectUri: window.location.origin,
      },
      cache: {
        cacheLocation: "sessionStorage",
      },
    };
    msalInstance = new PublicClientApplication(msalConfig);
    await msalInstance.initialize();

    msalInstance.addEventCallback((event) => {
      if (
        event.eventType === EventType.LOGIN_SUCCESS &&
        event.payload &&
        "account" in event.payload
      ) {
        const account = event.payload.account as AccountInfo;
        msalInstance?.setActiveAccount(account);
      }
    });
  }

  return msalInstance;
}

export async function acquireApiToken(
  config: AuthConfig,
): Promise<string | null> {
  const instance = await getMsalInstance(config);
  if (!instance) {
    return null;
  }

  const scope = resolveScope(config);
  if (!scope) {
    return null;
  }

  const account =
    instance.getActiveAccount() ?? instance.getAllAccounts()[0] ?? null;
  if (!account) {
    return null;
  }

  try {
    const result = await instance.acquireTokenSilent({
      account,
      scopes: [scope],
    });
    return result.accessToken;
  } catch {
    const result = await instance.loginPopup({ scopes: [scope] });
    instance.setActiveAccount(result.account);
    return result.accessToken;
  }
}

export async function signInWithMicrosoft(config: AuthConfig): Promise<void> {
  const instance = await getMsalInstance(config);
  const scope = resolveScope(config);
  if (!instance || !scope) {
    throw new Error("Entra ID is not configured");
  }
  const result = await instance.loginPopup({ scopes: [scope] });
  instance.setActiveAccount(result.account);
}

export async function signOutMicrosoft(config: AuthConfig): Promise<void> {
  const instance = await getMsalInstance(config);
  if (!instance) {
    return;
  }
  const account = instance.getActiveAccount();
  if (account) {
    await instance.logoutPopup({ account });
  }
}