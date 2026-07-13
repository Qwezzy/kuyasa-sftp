import { useMutation } from "@tanstack/react-query";
import { useQuery } from "@tanstack/react-query";
import { api, getApiToken, setApiToken } from "../api/client";
import { useAuth } from "../auth/AuthProvider";

type DashboardProfile = {
  profile_id: string;
  bank_name: string;
  last_transfer_outcome: string | null;
  last_transfer_at: string | null;
  highlight_failure: boolean;
  freeze_active: boolean;
  freeze_end_date: string | null;
  connection_status: string;
};

type DashboardResponse = {
  profiles: DashboardProfile[];
  freeze_active: boolean;
  freeze_end_date: string | null;
};

export default function DashboardPage() {
  const { config } = useAuth();
  const token = getApiToken() ?? "";
  const showStaticToken = !config?.entra_enabled || config.auth_mode === "either";

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["dashboard"],
    queryFn: async () => {
      const res = await api.get<DashboardResponse>("/dashboard");
      return res.data;
    },
    refetchInterval: 30_000,
    enabled: Boolean(getApiToken()),
  });

  const testConnection = useMutation({
    mutationFn: async (profileId: string) => {
      const res = await api.post(`/system/connection-test/${profileId}`);
      return res.data;
    },
  });

  return (
    <section>
      {showStaticToken && (
        <div className="panel">
          <h2>API Token</h2>
          <p className="muted">
            {config?.entra_enabled
              ? "Optional fallback bearer token (AUTH_MODE=either)"
              : "Set your bearer token (KUYASA_API_SECRET)"}
          </p>
          <div className="row">
            <input
              type="password"
              defaultValue={token}
              placeholder="Bearer token"
              onBlur={(e) => setApiToken(e.target.value)}
            />
            <button onClick={() => refetch()}>Refresh</button>
          </div>
        </div>
      )}

      {!getApiToken() && (
        <p className="warn">
          {config?.entra_enabled
            ? "Sign in with Microsoft or enter a fallback API token."
            : "Enter an API token to load dashboard data."}
        </p>
      )}

      {isLoading && <p>Loading dashboard…</p>}
      {error && <p className="error">Failed to load dashboard.</p>}

      {data?.freeze_active && (
        <div className="banner freeze">
          Freeze window active until {data.freeze_end_date}
        </div>
      )}

      <div className="cards">
        {data?.profiles.map((profile) => (
          <article
            key={profile.profile_id}
            className={`card ${profile.highlight_failure ? "failed" : ""}`}
          >
            <h3>{profile.bank_name}</h3>
            <p>
              Last outcome:{" "}
              <strong>{profile.last_transfer_outcome ?? "—"}</strong>
            </p>
            <p className="muted">
              {profile.last_transfer_at
                ? new Date(profile.last_transfer_at).toLocaleString()
                : "No transfers yet"}
            </p>
            {profile.highlight_failure && (
              <span className="badge">Unacknowledged failure</span>
            )}
            <button
              onClick={() => testConnection.mutate(profile.profile_id)}
              disabled={testConnection.isPending}
            >
              Test Connection
            </button>
            {testConnection.data && (
              <p className="muted">
                {testConnection.data.success ? "Connected" : "Failed"} (
                {Math.round(testConnection.data.latency_ms)} ms)
              </p>
            )}
          </article>
        ))}
      </div>
    </section>
  );
}