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
  const [speciesFilter, setSpeciesFilter] = useState("");
  const [nodeFilter, setNodeFilter] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);
  const [busyAll, setBusyAll] = useState(false);

  const loadData = useCallback(async () => {
    const [d, a] = await Promise.all([
      apiClient.listDetections({
        limit: 50,
        species: speciesFilter.trim() || undefined,
        node_id: nodeFilter.trim() || undefined,
      }),
      apiClient.listAlerts(filterAck === "all" ? undefined : filterAck === "ack"),
    ]);
    setDetections(d);
    setAlerts(a);
  }, [filterAck, speciesFilter, nodeFilter]);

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

  const unackAlerts = alerts.filter((a) => !a.ack_at);

  const acknowledgeAll = async () => {
    if (unackAlerts.length === 0) return;
    setBusyAll(true);
    try {
      await Promise.all(unackAlerts.map((a) => apiClient.acknowledgeAlert(a.id)));
      await loadData();
      onAlertsChanged();
    } finally {
      setBusyAll(false);
    }
  };

  return (
    <div className="grid-2">
      <section className="card" style={{ display: "grid", gap: "0.75rem", alignContent: "start" }}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
          <h2 className="section-title">Detections</h2>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem", alignItems: "center" }}>
            <input
              className="input"
              style={{ width: 130 }}
              placeholder="Species"
              aria-label="Filter detections by species"
              value={speciesFilter}
              onChange={(e) => setSpeciesFilter(e.target.value)}
            />
            <input
              className="input"
              style={{ width: 115 }}
              placeholder="Node ID"
              aria-label="Filter detections by node"
              value={nodeFilter}
              onChange={(e) => setNodeFilter(e.target.value)}
            />
            <button type="button" className="btn" onClick={() => void loadData()}>
              Refresh
            </button>
          </div>
        </div>

        <table className="table">
          <thead>
            <tr>
              <th>Species</th>
              <th>Node</th>
              <th>Confidence</th>
              <th>Hops</th>
              <th>Time</th>
            </tr>
          </thead>
          <tbody>
            {detections.map((d) => {
              const pct = Math.max(0, Math.min(100, d.confidence * 100));
              return (
                <tr key={d.id}>
                  <td><strong>{d.label}</strong></td>
                  <td className="mono">{d.node_id}</td>
                  <td>
                    <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
                      <div className="meter-track" style={{ width: 52 }}>
                        <div
                          className="meter-fill"
                          style={{ width: `${pct}%`, backgroundColor: "var(--accent)" }}
                        />
                      </div>
                      <span className="mono" style={{ fontSize: "0.78rem" }}>{pct.toFixed(1)}%</span>
                    </div>
                  </td>
                  <td className="mono">{d.hops}</td>
                  <td className="mono" style={{ fontSize: "0.77rem", color: "var(--muted)" }}>
                    {new Date(d.ts).toLocaleString()}
                  </td>
                </tr>
              );
            })}
            {detections.length === 0 && (
              <tr>
                <td colSpan={5} style={{ color: "var(--muted)" }}>
                  No detections recorded yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </section>

      <section className="card" style={{ display: "grid", gap: "0.75rem", alignContent: "start" }}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
          <h2 className="section-title">Alerts</h2>
          <div style={{ display: "flex", gap: "0.45rem", alignItems: "center" }}>
            {unackAlerts.length > 0 && (
              <button
                type="button"
                className="btn"
                disabled={busyAll}
                onClick={() => void acknowledgeAll()}
              >
                {busyAll ? "Updating..." : "Acknowledge all"}
              </button>
            )}
            <select
              aria-label="Alert filter"
              className="select"
              value={filterAck}
              onChange={(e) => setFilterAck(e.target.value as "all" | "open" | "ack")}
            >
              <option value="all">All</option>
              <option value="open">Unacknowledged</option>
              <option value="ack">Acknowledged</option>
            </select>
          </div>
        </div>

        <div style={{ display: "grid", gap: "0.55rem" }}>
          {alerts.map((a) => (
            <div
              key={a.id}
              style={{
                padding: "0.65rem 0.75rem",
                background: "var(--surface-alt)",
                border: "1px solid var(--border)",
                borderRadius: 3,
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: "0.75rem",
              }}
            >
              <div>
                <div style={{ display: "flex", gap: "0.45rem", alignItems: "center" }}>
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
                  <strong className="mono" style={{ fontSize: "0.82rem" }}>
                    {a.node_id ?? a.gateway_id ?? "System"}
                  </strong>
                </div>
                <div style={{ marginTop: "0.25rem", fontSize: "0.85rem" }}>{a.message}</div>
                <div className="mono" style={{ fontSize: "0.74rem", color: "var(--muted)", marginTop: "0.2rem" }}>
                  {new Date(a.created_at).toLocaleString()}
                  {a.ack_at ? ` · Acknowledged by ${a.ack_by_email ?? a.ack_by} at ${new Date(a.ack_at).toLocaleTimeString()}` : ""}
                </div>
              </div>
              {!a.ack_at && (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busyId === a.id || busyAll}
                  onClick={() => void acknowledge(a.id)}
                >
                  {busyId === a.id ? "..." : "Acknowledge"}
                </button>
              )}
            </div>
          ))}
          {alerts.length === 0 && (
            <p style={{ color: "var(--muted)", margin: 0 }}>No alerts match filter.</p>
          )}
        </div>
      </section>
    </div>
  );
};
