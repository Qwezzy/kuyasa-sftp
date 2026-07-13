import { useQuery, useMutation } from "@tanstack/react-query";
import { api, getApiToken } from "../api/client";

type Transfer = {
  id: string;
  profile_id: string;
  direction: string;
  filename: string;
  status: string;
  attempt_count: number;
  last_error: string | null;
  queued_at: string;
  completed_at: string | null;
  is_acknowledged: boolean;
};

type TransferList = {
  items: Transfer[];
  total: number;
};

export default function TransfersPage() {
  const { data, refetch, isLoading } = useQuery({
    queryKey: ["transfers"],
    queryFn: async () => {
      const res = await api.get<TransferList>("/transfers");
      return res.data;
    },
    enabled: Boolean(getApiToken()),
  });

  const requeue = useMutation({
    mutationFn: (id: string) => api.post(`/transfers/${id}/requeue`),
    onSuccess: () => refetch(),
  });

  const acknowledge = useMutation({
    mutationFn: (id: string) => api.post(`/transfers/${id}/acknowledge`),
    onSuccess: () => refetch(),
  });

  if (!getApiToken()) {
    return <p className="warn">Set an API token on the Dashboard page first.</p>;
  }

  return (
    <section>
      <h2>Transfer History</h2>
      {isLoading && <p>Loading transfers…</p>}
      <table>
        <thead>
          <tr>
            <th>File</th>
            <th>Direction</th>
            <th>Status</th>
            <th>Attempts</th>
            <th>Error</th>
            <th>Queued</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {data?.items.map((t) => (
            <tr key={t.id}>
              <td>{t.filename}</td>
              <td>{t.direction}</td>
              <td>{t.status}</td>
              <td>{t.attempt_count}</td>
              <td>{t.last_error ?? "—"}</td>
              <td>{new Date(t.queued_at).toLocaleString()}</td>
              <td className="row">
                {t.status === "FAILED" && (
                  <button onClick={() => requeue.mutate(t.id)}>Requeue</button>
                )}
                {!t.is_acknowledged && t.status === "FAILED" && (
                  <button onClick={() => acknowledge.mutate(t.id)}>
                    Acknowledge
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}