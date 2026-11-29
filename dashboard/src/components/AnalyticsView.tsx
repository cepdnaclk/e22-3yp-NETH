import React, { useCallback, useEffect, useState } from "react";
import {
  BarElement,
  CategoryScale,
  Chart as ChartJS,
  Legend,
  LinearScale,
  LineElement,
  PointElement,
  Title,
  Tooltip,
} from "chart.js";
import { Bar, Line } from "react-chartjs-2";
import { apiClient } from "../api/client";
import type { NodeSummary, TrendsResponse } from "../types/api";

ChartJS.register(
  CategoryScale,
  LinearScale,
  PointElement,
  LineElement,
  BarElement,
  Title,
  Tooltip,
  Legend
);

interface AnalyticsViewProps {
  nodes: NodeSummary[];
}

export const AnalyticsView: React.FC<AnalyticsViewProps> = ({ nodes }) => {
  const [selectedNodes, setSelectedNodes] = useState<string[]>([]);
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [trends, setTrends] = useState<TrendsResponse | null>(null);

  const loadTrends = useCallback(async () => {
    const res = await apiClient.getTrends({
      nodeIds: selectedNodes,
      startDate: startDate || undefined,
      endDate: endDate || undefined,
    });
    setTrends(res);
  }, [selectedNodes, startDate, endDate]);

  useEffect(() => {
    void loadTrends();
  }, [loadTrends]);

  const toggleNode = (nid: string) => {
    setSelectedNodes((prev) =>
      prev.includes(nid) ? prev.filter((x) => x !== nid) : [...prev, nid]
    );
  };

  const firstSeries = trends?.nodes[0]?.points ?? [];
  const timeLabels = firstSeries.map((p) => new Date(p.ts).toLocaleTimeString());

  const powerStorageData = {
    labels: timeLabels,
    datasets: (trends?.nodes ?? []).flatMap((n, idx) => [
      {
        label: `${n.node_id} Battery %`,
        data: n.points.map((p) => p.battery_pct),
        borderColor: idx % 2 === 0 ? "#16a34a" : "#0284c7",
        tension: 0.25,
      },
      {
        label: `${n.node_id} Storage %`,
        data: n.points.map((p) => p.storage_pct),
        borderColor: idx % 2 === 0 ? "#d97706" : "#9333ea",
        borderDash: [5, 4],
        tension: 0.25,
      },
    ]),
  };

  const climateData = {
    labels: timeLabels,
    datasets: (trends?.nodes ?? []).flatMap((n) => [
      {
        label: `${n.node_id} Temp °C`,
        data: n.points.map((p) => p.temp_c),
        borderColor: "#dc2626",
        tension: 0.25,
      },
      {
        label: `${n.node_id} Humidity %`,
        data: n.points.map((p) => p.humidity_pct),
        borderColor: "#2563eb",
        tension: 0.25,
      },
    ]),
  };

  const captureFreqData = {
    labels: (trends?.capture_frequency ?? []).map((b) => new Date(b.bucket).toLocaleString()),
    datasets: [
      {
        label: "Photos Captured",
        data: (trends?.capture_frequency ?? []).map((b) => b.photo_count),
        borderColor: "#0f766e",
        tension: 0.2,
      },
      {
        label: "On-Device Detections",
        data: (trends?.capture_frequency ?? []).map((b) => b.detection_count),
        borderColor: "#b45309",
        tension: 0.2,
      },
    ],
  };

  const speciesData = {
    labels: (trends?.species_frequency ?? []).map((s) => s.label),
    datasets: [
      {
        label: "Detection Count",
        data: (trends?.species_frequency ?? []).map((s) => s.count),
        backgroundColor: "#1e5631",
      },
    ],
  };

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      <section className="card" style={{ display: "grid", gap: "0.75rem" }}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
          <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Node Trends & Species Analytics (Chart.js)</h2>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem" }}>
            <input
              type="date"
              className="input"
              aria-label="Analytics start date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
            />
            <input
              type="date"
              className="input"
              aria-label="Analytics end date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
            />
          </div>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem", alignItems: "center" }}>
          <span style={{ fontSize: "0.88rem", color: "var(--muted)" }}>Filter Nodes:</span>
          {nodes.map((n) => (
            <button
              key={n.node_id}
              type="button"
              className={`btn ${selectedNodes.includes(n.node_id) ? "btn-primary" : ""}`}
              onClick={() => toggleNode(n.node_id)}
            >
              {n.node_id}
            </button>
          ))}
        </div>
      </section>

      <div className="grid-2">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Battery & Storage Depletion</h3>
          <Line data={powerStorageData} />
        </div>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Temperature & Humidity</h3>
          <Line data={climateData} />
        </div>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Capture Frequency</h3>
          <Line data={captureFreqData} />
        </div>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Species Detection Frequency</h3>
          <Bar data={speciesData} />
        </div>
      </div>
    </div>
  );
};
