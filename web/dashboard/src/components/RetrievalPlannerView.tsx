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

  const urgentCount = plan.filter((p) => p.priority_score >= 70).length;
  const meanStorage =
    plan.length > 0
      ? Math.round(plan.reduce((sum, p) => sum + p.effective_storage_pct, 0) / plan.length)
      : null;
  const nextTarget = plan[0]?.node_id ?? null;

  return (
    <div style={{ display: "grid", gap: "0.75rem" }}>
      <div className="kpi-strip">
        <div className="kpi-card">
          <div className="hud-label">Urgent Nodes</div>
          <div className="kpi-value mono">{urgentCount}</div>
        </div>
        <div className="kpi-card">
          <div className="hud-label">Mean Storage</div>
          <div className="kpi-value mono">{meanStorage !== null ? `${meanStorage}%` : "—"}</div>
        </div>
        <div className="kpi-card">
          <div className="hud-label">Next Target</div>
          <div className="kpi-value mono">{nextTarget ?? "—"}</div>
        </div>
      </div>

      <section className="card" style={{ display: "grid", gap: "0.75rem" }}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
          <div>
            <h2 className="section-title">Retrieval Queue</h2>
            <p style={{ margin: "0.2rem 0 0", color: "var(--muted)", fontSize: "0.8rem" }}>
              Ranked by storage fill, growth rate, and capture activity.
            </p>
          </div>
          <input
            className="input"
            placeholder="Trip note (optional)"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </div>

        <table className="table">
          <thead>
            <tr>
              <th>Rank</th>
              <th>Node</th>
              <th>Score</th>
              <th>Storage</th>
              <th>Rate</th>
              <th>Est. Full</th>
              <th>Battery</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {plan.map((item, idx) => {
              const storagePct = Math.max(0, Math.min(100, item.effective_storage_pct));
              return (
                <tr key={item.node_id}>
                  <td className="mono"><strong>#{idx + 1}</strong></td>
                  <td className="mono">{item.node_id}</td>
                  <td>
                    <span
                      className={`badge mono ${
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
                  <td>
                    <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
                      <div className="meter-track" style={{ width: 64 }}>
                        <div
                          className="meter-fill"
                          style={{
                            width: `${storagePct}%`,
                            backgroundColor:
                              storagePct >= 80
                                ? "var(--danger)"
                                : storagePct >= 60
                                ? "var(--warn)"
                                : "var(--ok)",
                          }}
                        />
                      </div>
                      <span className="mono" style={{ fontSize: "0.78rem" }}>
                        {item.effective_storage_pct.toFixed(0)}% (raw {item.storage_pct.toFixed(0)}%)
                      </span>
                    </div>
                  </td>
                  <td className="mono">{item.capture_rate_per_hour.toFixed(1)} / hr</td>
                  <td className="mono">
                    {item.estimated_hours_until_full !== null
                      ? `${item.estimated_hours_until_full.toFixed(1)} hrs`
                      : "Steady"}
                  </td>
                  <td className="mono">{item.battery_pct.toFixed(0)}%</td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={busyNode === item.node_id}
                      onClick={() => void markDone(item.node_id)}
                    >
                      {busyNode === item.node_id ? "Saving..." : "Mark Retrieved"}
                    </button>
                  </td>
                </tr>
              );
            })}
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
    </div>
  );
};
