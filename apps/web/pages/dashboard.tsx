import { useEffect, useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

export default function DashboardPage() {
  const [data, setData] = useState<any>(null);

  useEffect(() => {
    fetch(`${API_BASE}/kpi?level=campaign&window=24h`)
      .then((res) => res.json())
      .then(setData)
      .catch(() => setData(null));
  }, []);

  return (
    <main className="page">
      <h1>Dashboard</h1>
      {!data && <p>No data yet</p>}
      {data && (
        <table className="table">
          <thead>
            <tr>
              <th>Scope</th>
              <th>Window</th>
              <th>Metrics</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>{data.scope_level}</td>
              <td>{data.window}</td>
              <td>{JSON.stringify(data.metrics)}</td>
            </tr>
          </tbody>
        </table>
      )}
    </main>
  );
}
