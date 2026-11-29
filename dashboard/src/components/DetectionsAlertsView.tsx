import React, { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import type { AlertItem, DetectionItem } from "../types/api";

interface DetectionsAlertsViewProps {
  onAlertsChanged: () => void;
}

export const DetectionsAlertsView: React.FC<DetectionsAlertsViewProps> = ({ onAlertsChanged }) => {
  const { lastEvent } = useAuth();
  const [detections, setDetections] = useState<DetectionItem[]>([]);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [filterAck, setFilterAck] = useState<"all" | "open" | "ack">("all");
  const [busyId, setBusyId] = useState<number | null>(null);

  const loadData = useCallback(async () => {
    const [d, a] = await Promise.all([
      apiClient.listDetections({ limit: 50 }),
      apiClient.listAlerts(filterAck === "all" ? undefined : filterAck === "ack"),
    ]);
    setDetections(d);
    setAlerts(a);
  }, [filterAck]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (!lastEvent) return;
    if (["detection", "alert", "alert_ack"].includes(lastEvent.type)) {
      void loadData();
      onAlertsChanged();
    }
  }, [lastEvent, loadData, onAlertsChanged]);

  const acknowledge = async (id: number) => {
    setBusyId(id);
    try {
      await apiClient.acknowledgeAlert(id);
      await loadData();
      onAlertsChanged();
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="grid-2">
      <section className="card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.75rem" }}>
          <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Live Detection Feed</h2>
          <button type="button" className="btn" onClick={() => void loadData()}>
            Refresh
          </button>
        </div>
        <table className="table">
          <thead>
            <tr>
              <th>Species</th>
              <th>Node</th>
              <th>Conf.</th>
              <th>Time</th>
            </tr>
          </thead>
          <tbody>
            {detections.map((d) => (
              <tr key={d.id}>
                <td><strong>{d.label}</strong></td>
                <td>{d.node_id}</td>
                <td>{(d.confidence * 100).toFixed(1)}%</td>
                <td>{new Date(d.ts).toLocaleString()}</td>
              </tr>
            ))}
            {detections.length === 0 && (
              <tr>
                <td colSpan={4} style={{ color: "var(--muted)" }}>
                  No detections recorded yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </section>

      <section className="card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.75rem" }}>
          <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Alerts & Audit Log</h2>
          <select
            aria-label="Alert filter"
            className="select"
            value={filterAck}
            onChange={(e) => setFilterAck(e.target.value as "all" | "open" | "ack")}
          >
            <option value="all">All Alerts</option>
            <option value="open">Unacknowledged</option>
            <option value="ack">Acknowledged</option>
          </select>
        </div>

        <div style={{ display: "grid", gap: "0.65rem" }}>
          {alerts.map((a) => (
            <div
              key={a.id}
              style={{
                padding: "0.75rem",
                border: "1px solid var(--border)",
                borderRadius: 6,
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: "0.75rem",
              }}
            >
              <div>
                <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
                  <span
                    className={`badge ${
                      a.severity === "critical"
                        ? "badge-danger"
                        : a.severity === "warning"
                        ? "badge-warn"
                        : "badge-info"
                    }`}
                  >
                    {a.type}
                  </span>
                  <strong>{a.node_id ?? a.gateway_id ?? "SYSTEM"}</strong>
                </div>
                <div style={{ marginTop: "0.25rem" }}>{a.message}</div>
                <div style={{ fontSize: "0.82rem", color: "var(--muted)" }}>
                  {new Date(a.created_at).toLocaleString()}
                  {a.ack_at ? ` · Ack by ${a.ack_by_email ?? a.ack_by} at ${new Date(a.ack_at).toLocaleTimeString()}` : ""}
                </div>
              </div>
              {!a.ack_at && (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busyId === a.id}
                  onClick={() => void acknowledge(a.id)}
                >
                  {busyId === a.id ? "..." : "Acknowledge"}
                </button>
              )}
            </div>
          ))}
          {alerts.length === 0 && <p style={{ color: "var(--muted)" }}>No alerts match filter.</p>}
        </div>
      </section>
    </div>
  );
};
