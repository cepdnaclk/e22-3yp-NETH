import React, { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import type { RetrievalPlanItem } from "../types/api";

export const RetrievalPlannerView: React.FC = () => {
  const { lastEvent } = useAuth();
  const [plan, setPlan] = useState<RetrievalPlanItem[]>([]);
  const [busyNode, setBusyNode] = useState<string | null>(null);
  const [notes, setNotes] = useState("");

  const loadPlan = useCallback(async () => {
    setPlan(await apiClient.getRetrievalPlan());
  }, []);

  useEffect(() => {
    void loadPlan();
  }, [loadPlan]);

  useEffect(() => {
    if (lastEvent?.type === "planner_update" || lastEvent?.type === "telemetry") {
      void loadPlan();
    }
  }, [lastEvent, loadPlan]);

  const markDone = async (nodeId: string) => {
    setBusyNode(nodeId);
    try {
      await apiClient.completeRetrieval(nodeId, notes.trim() || "Field SD card retrieved");
      setNotes("");
      await loadPlan();
    } finally {
      setBusyNode(null);
    }
  };

  return (
    <section className="card" style={{ display: "grid", gap: "0.75rem" }}>
      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
        <div>
          <h2 style={{ margin: 0, fontSize: "1.1rem" }}>SD Card Retrieval Priority Planner</h2>
          <p style={{ margin: "0.2rem 0 0", color: "var(--muted)", fontSize: "0.9rem" }}>
            Dynamically ranked by storage fill level, depletion growth, and capture rate (FR-RET-01..05).
          </p>
        </div>
        <input
          className="input"
          placeholder="Optional trip note..."
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
        />
      </div>

      <table className="table">
        <thead>
          <tr>
            <th>Rank</th>
            <th>Node</th>
            <th>Priority Score</th>
            <th>Effective Storage</th>
            <th>Capture Rate</th>
            <th>Est. Full In</th>
            <th>Battery</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody>
          {plan.map((item, idx) => (
            <tr key={item.node_id}>
              <td><strong>#{idx + 1}</strong></td>
              <td>{item.node_id}</td>
              <td>
                <span
                  className={`badge ${
                    item.priority_score >= 70
                      ? "badge-danger"
                      : item.priority_score >= 40
                      ? "badge-warn"
                      : "badge-ok"
                  }`}
                >
                  {item.priority_score.toFixed(1)}
                </span>
              </td>
              <td>{item.effective_storage_pct.toFixed(0)}% (raw {item.storage_pct.toFixed(0)}%)</td>
              <td>{item.capture_rate_per_hour.toFixed(1)} / hr</td>
              <td>
                {item.estimated_hours_until_full !== null
                  ? `${item.estimated_hours_until_full.toFixed(1)} hrs`
                  : "Steady"}
              </td>
              <td>{item.battery_pct.toFixed(0)}%</td>
              <td>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busyNode === item.node_id}
                  onClick={() => void markDone(item.node_id)}
                >
                  {busyNode === item.node_id ? "Resetting..." : "Mark Retrieval Done"}
                </button>
              </td>
            </tr>
          ))}
          {plan.length === 0 && (
            <tr>
              <td colSpan={8} style={{ color: "var(--muted)" }}>
                No camera nodes available for retrieval planning.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </section>
  );
};
