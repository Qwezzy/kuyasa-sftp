import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  acquireApiToken,
  loadAuthConfig,
  signInWithMicrosoft,
  signOutMicrosoft,
  type AuthConfig,
} from "./msal";
import { setApiToken, getApiToken } from "../api/client";

type AuthContextValue = {
  config: AuthConfig | null;
  loading: boolean;
  entraSignedIn: boolean;
  signIn: () => Promise<void>;
  signOut: () => Promise<void>;
  refreshToken: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [entraSignedIn, setEntraSignedIn] = useState(false);

  const refreshToken = useCallback(async () => {
    if (!config?.entra_enabled) {
      return;
    }
    const token = await acquireApiToken(config);
    if (token) {
      setApiToken(token);
      setEntraSignedIn(true);
    }
  }, [config]);

  useEffect(() => {
    loadAuthConfig()
      .then(async (loaded) => {
        setConfig(loaded);
        if (loaded.entra_enabled) {
          await refreshToken();
        }
      })
      .finally(() => setLoading(false));
  }, [refreshToken]);

  const signIn = useCallback(async () => {
    if (!config) {
      return;
    }
    await signInWithMicrosoft(config);
    await refreshToken();
  }, [config, refreshToken]);

  const signOut = useCallback(async () => {
    if (config) {
      await signOutMicrosoft(config);
    }
    setApiToken("");
    setEntraSignedIn(false);
  }, [config]);

  const value = useMemo(
    () => ({
      config,
      loading,
      entraSignedIn: entraSignedIn || Boolean(getApiToken()),
      signIn,
      signOut,
      refreshToken,
    }),
    [config, loading, entraSignedIn, signIn, signOut, refreshToken],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return ctx;
}