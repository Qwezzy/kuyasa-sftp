import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, getApiToken } from "../api/client";

type AuditEntry = {
  id: number;
  event_time: string;
  profile_id: string | null;
  event_type: string;
  filename: string | null;
  outcome: string | null;
  error_message: string | null;
};

type AuditList = {
  items: AuditEntry[];
  total: number;
};

export default function AuditPage() {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");

  const { data, isLoading } = useQuery({
    queryKey: ["audit", start, end],
    queryFn: async () => {
      const params: Record<string, string> = {};
      if (start) params.start = new Date(start).toISOString();
      if (end) params.end = new Date(end).toISOString();
      const res = await api.get<AuditList>("/audit", { params });
      return res.data;
    },
    enabled: Boolean(getApiToken()),
  });

  const exportCsv = () => {
    if (!start || !end) return;
    const url = `/api/v1/audit/export?start=${encodeURIComponent(new Date(start).toISOString())}&end=${encodeURIComponent(new Date(end).toISOString())}`;
    const token = getApiToken();
    fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then((r) => r.blob())
      .then((blob) => {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "audit_export.csv";
        a.click();
      });
  };

  if (!getApiToken()) {
    return <p className="warn">Set an API token on the Dashboard page first.</p>;
  }

  return (
    <section>
      <h2>Audit Log</h2>
      <div className="row panel">
        <label>
          Start
          <input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
        </label>
        <label>
          End
          <input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} />
        </label>
        <button onClick={exportCsv} disabled={!start || !end}>
          Export CSV
        </button>
      </div>

      {isLoading && <p>Loading audit entries…</p>}
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Event</th>
            <th>Profile</th>
            <th>File</th>
            <th>Outcome</th>
            <th>Error</th>
          </tr>
        </thead>
        <tbody>
          {data?.items.map((e) => (
            <tr key={e.id}>
              <td>{new Date(e.event_time).toLocaleString()}</td>
              <td>{e.event_type}</td>
              <td>{e.profile_id ?? "—"}</td>
              <td>{e.filename ?? "—"}</td>
              <td>{e.outcome ?? "—"}</td>
              <td>{e.error_message ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}