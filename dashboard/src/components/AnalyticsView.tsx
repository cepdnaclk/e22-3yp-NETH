import React, { useCallback, useEffect, useMemo, useState } from "react";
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
import { useTheme } from "../context/ThemeContext";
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
  const { theme } = useTheme();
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

  const chartOptions = useMemo(() => {
    const tickColor = theme === "dark" ? "#7c8796" : theme === "light" ? "#5d626b" : "#000000";
    const gridColor =
      theme === "dark"
        ? "rgba(32, 39, 48, 0.75)"
        : theme === "light"
        ? "rgba(213, 209, 199, 0.85)"
        : "rgba(0, 0, 0, 0.25)";
    return {
      responsive: true,
      plugins: {
        legend: { labels: { color: tickColor } },
      },
      scales: {
        x: { ticks: { color: tickColor }, grid: { color: gridColor } },
        y: { ticks: { color: tickColor }, grid: { color: gridColor } },
      },
    };
  }, [theme]);

  const avgBattery =
    nodes.length > 0
      ? Math.round(nodes.reduce((sum, n) => sum + n.battery_pct, 0) / nodes.length)
      : null;
  const peakStorage =
    nodes.length > 0 ? Math.max(...nodes.map((n) => n.storage_pct)) : null;
  const totalDetections = (trends?.species_frequency ?? []).reduce(
    (sum, s) => sum + s.count,
    0
  );
  const topSpecies = (trends?.species_frequency ?? []).reduce<{
    label: string;
    count: number;
  } | null>(
    (best, cur) => (!best || cur.count > best.count ? cur : best),
    null
  );

  const firstSeries = trends?.nodes[0]?.points ?? [];
  const timeLabels = firstSeries.map((p) => new Date(p.ts).toLocaleTimeString());

  const powerStorageData = {
    labels: timeLabels,
    datasets: (trends?.nodes ?? []).flatMap((n, idx) => [
      {
        label: `${n.node_id} Battery %`,
        data: n.points.map((p) => p.battery_pct),
        borderColor: idx % 2 === 0 ? "#4fae7c" : "#7baec4",
        tension: 0.25,
      },
      {
        label: `${n.node_id} Storage %`,
        data: n.points.map((p) => p.storage_pct),
        borderColor: idx % 2 === 0 ? "#d8a354" : "#d45b5b",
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
        borderColor: "#d45b5b",
        tension: 0.25,
      },
      {
        label: `${n.node_id} Humidity %`,
        data: n.points.map((p) => p.humidity_pct),
        borderColor: "#7baec4",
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
        borderColor: "#4fae7c",
        tension: 0.2,
      },
      {
        label: "On-Device Detections",
        data: (trends?.capture_frequency ?? []).map((b) => b.detection_count),
        borderColor: "#d8a354",
        tension: 0.2,
      },
    ],
  };

  const speciesData = {
    labels: (trends?.species_frequency ?? []).map((s) => s.label),
    datasets: [
      {
        label: "Detections",
        data: (trends?.species_frequency ?? []).map((s) => s.count),
        backgroundColor: "#d8a354",
      },
    ],
  };

  return (
    <div style={{ display: "grid", gap: "0.75rem" }}>
      <div className="kpi-strip">
        <div className="kpi-card">
          <div className="hud-label">Avg Battery</div>
          <div className="kpi-value mono">{avgBattery !== null ? `${avgBattery}%` : "—"}</div>
        </div>
        <div className="kpi-card">
          <div className="hud-label">Peak Storage</div>
          <div className="kpi-value mono">{peakStorage !== null ? `${peakStorage}%` : "—"}</div>
        </div>
        <div className="kpi-card">
          <div className="hud-label">Detections</div>
          <div className="kpi-value mono">{totalDetections}</div>
        </div>
        <div className="kpi-card">
          <div className="hud-label">Top Species</div>
          <div className="kpi-value">{topSpecies ? topSpecies.label : "—"}</div>
        </div>
      </div>

      <section className="card" style={{ display: "grid", gap: "0.65rem" }}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
          <h2 className="section-title">Analytics</h2>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "0.45rem" }}>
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

        <div style={{ display: "flex", flexWrap: "wrap", gap: "0.35rem", alignItems: "center" }}>
          <span style={{ fontSize: "0.8rem", color: "var(--muted)" }}>Nodes:</span>
          {nodes.map((n) => (
            <button
              key={n.node_id}
              type="button"
              className={`btn mono ${selectedNodes.includes(n.node_id) ? "btn-primary" : ""}`}
              style={{ minHeight: 26, padding: "0.15rem 0.5rem", fontSize: "0.75rem" }}
              onClick={() => toggleNode(n.node_id)}
            >
              {n.node_id}
            </button>
          ))}
        </div>
      </section>

      <div className="grid-2">
        <div className="card">
          <h3 style={{ margin: "0 0 0.65rem", fontSize: "0.92rem", fontWeight: 600 }}>Battery & Storage</h3>
          <Line data={powerStorageData} options={chartOptions} />
        </div>
        <div className="card">
          <h3 style={{ margin: "0 0 0.65rem", fontSize: "0.92rem", fontWeight: 600 }}>Temperature & Humidity</h3>
          <Line data={climateData} options={chartOptions} />
        </div>
        <div className="card">
          <h3 style={{ margin: "0 0 0.65rem", fontSize: "0.92rem", fontWeight: 600 }}>Capture Activity</h3>
          <Line data={captureFreqData} options={chartOptions} />
        </div>
        <div className="card">
          <h3 style={{ margin: "0 0 0.65rem", fontSize: "0.92rem", fontWeight: 600 }}>Species Distribution</h3>
          <Bar data={speciesData} options={chartOptions} />
        </div>
      </div>
    </div>
  );
};
