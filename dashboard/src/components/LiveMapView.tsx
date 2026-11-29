import React, { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import type { NodeSummary } from "../types/api";

interface LiveMapViewProps {
  nodes: NodeSummary[];
  onRefreshNodes: () => Promise<void>;
}

export function nodeMarkerColor(node: NodeSummary): string {
  if (node.status === "offline") return "#b91c1c";
  if (node.status === "sleeping") return "#64748b";
  if (node.battery_pct < 15) return "#dc2626";
  if (node.battery_pct < 30) return "#d97706";
  return "#16a34a";
}

export const LiveMapView: React.FC<LiveMapViewProps> = ({ nodes, onRefreshNodes }) => {
  const { lastEvent } = useAuth();
  const mapElRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerGroupRef = useRef<L.LayerGroup | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [pulsingNodeId, setPulsingNodeId] = useState<string | null>(null);
  const [cmdMsg, setCmdMsg] = useState<string | null>(null);

  const selectedNode = useMemo(
    () => nodes.find((n) => n.node_id === selectedId) ?? nodes[0] ?? null,
    [nodes, selectedId]
  );

  // React immediately (<1s) on SSE detection/telemetry updates
  useEffect(() => {
    if (!lastEvent) return;
    if (lastEvent.type === "detection") {
      const nid = String(lastEvent.data.node_id ?? "");
      if (nid) {
        setPulsingNodeId(nid);
        setSelectedId((prev) => prev ?? nid);
        const t = window.setTimeout(() => setPulsingNodeId(null), 4000);
        void onRefreshNodes();
        return () => window.clearTimeout(t);
      }
    } else if (lastEvent.type === "telemetry" || lastEvent.type === "node_status") {
      void onRefreshNodes();
    }
  }, [lastEvent, onRefreshNodes]);

  useEffect(() => {
    if (!mapElRef.current || mapRef.current) return;
    const map = L.map(mapElRef.current).setView([7.25, 80.59], 10);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19,
    }).addTo(map);
    const group = L.layerGroup().addTo(map);
    mapRef.current = map;
    layerGroupRef.current = group;

    return () => {
      map?.remove?.();
      mapRef.current = null;
      layerGroupRef.current = null;
    };
  }, []);

  useEffect(() => {
    const group = layerGroupRef.current;
    if (!group) return;
    group.clearLayers();
    for (const node of nodes) {
      if (node.lat === 0 && node.lng === 0) continue;
      const color = nodeMarkerColor(node);
      const isPulse = pulsingNodeId === node.node_id;
      const marker = L.circleMarker([node.lat, node.lng], {
        radius: isPulse ? 14 : 9,
        color: isPulse ? "#ef4444" : "#111827",
        weight: isPulse ? 3 : 2,
        fillColor: color,
        fillOpacity: 0.9,
      });
      marker.bindTooltip(`${node.node_id} (${node.battery_pct}% bat)`);
      marker.on("click", () => setSelectedId(node.node_id));
      marker.addTo(group);
    }
  }, [nodes, pulsingNodeId]);

  const quickQuery = async (nodeId: string) => {
    setCmdMsg(null);
    try {
      await apiClient.sendCommand({ node_id: nodeId, type: "QUERY_STATUS", params: {} });
      setCmdMsg(`QUERY_STATUS dispatched to ${nodeId}`);
    } catch (err) {
      setCmdMsg(err instanceof Error ? err.message : "Failed dispatching command");
    }
  };

  return (
    <div className="grid-2" style={{ gridTemplateColumns: "2fr 1fr" }}>
      <div className="card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.75rem" }}>
          <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Live Reserve Node Map (OpenStreetMap)</h2>
          <button type="button" className="btn" onClick={() => void onRefreshNodes()}>
            Refresh Nodes
          </button>
        </div>
        <div ref={mapElRef} className="map-container" aria-label="Reserve Leaflet Map" />
        <div style={{ display: "flex", flexWrap: "wrap", gap: "0.6rem", marginTop: "0.75rem" }}>
          {nodes.map((n) => (
            <button
              key={n.node_id}
              type="button"
              className={`btn ${selectedNode?.node_id === n.node_id ? "btn-primary" : ""} ${
                pulsingNodeId === n.node_id ? "pulse-ring" : ""
              }`}
              onClick={() => {
                setSelectedId(n.node_id);
                if (mapRef.current && (n.lat !== 0 || n.lng !== 0)) {
                  mapRef.current.setView([n.lat, n.lng], 13);
                }
              }}
            >
              <span
                style={{
                  display: "inline-block",
                  width: 10,
                  height: 10,
                  borderRadius: "50%",
                  backgroundColor: nodeMarkerColor(n),
                  marginRight: 6,
                }}
              />
              {n.node_id} ({n.battery_pct}%)
            </button>
          ))}
        </div>
      </div>

      <aside className="card" aria-label="Node inspector">
        <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>Node Inspector</h2>
        {!selectedNode ? (
          <p style={{ color: "var(--muted)" }}>No nodes registered yet. Waiting for telemetry.</p>
        ) : (
          <div style={{ display: "grid", gap: "0.65rem" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <strong>{selectedNode.node_id}</strong>
              <span
                className={`badge ${
                  selectedNode.status === "online"
                    ? "badge-ok"
                    : selectedNode.status === "offline"
                    ? "badge-danger"
                    : "badge-info"
                }`}
              >
                {selectedNode.status.toUpperCase()}
              </span>
            </div>
            <div>Battery: <strong>{selectedNode.battery_pct}%</strong></div>
            <div>SD Storage Used: <strong>{selectedNode.storage_pct}%</strong></div>
            <div>
              GPS: <code>{selectedNode.lat.toFixed(5)}, {selectedNode.lng.toFixed(5)}</code>
            </div>
            <div>
              Last Heartbeat:{" "}
              <span>
                {selectedNode.last_heartbeat_at
                  ? new Date(selectedNode.last_heartbeat_at).toLocaleString()
                  : "Never"}
              </span>
            </div>
            {selectedNode.latest_climate && (
              <div style={{ padding: "0.5rem", background: "var(--surface-alt)", borderRadius: 6 }}>
                <div>Temp: {selectedNode.latest_climate.temp_c ?? "—"} °C</div>
                <div>Humidity: {selectedNode.latest_climate.humidity_pct ?? "—"} %</div>
                <div>Pressure: {selectedNode.latest_climate.pressure_hpa ?? "—"} hPa</div>
              </div>
            )}
            <div style={{ padding: "0.5rem", background: "var(--surface-alt)", borderRadius: 6 }}>
              <div style={{ fontWeight: 600 }}>Latest Detection</div>
              {selectedNode.latest_detection ? (
                <>
                  <div>
                    Species: <strong>{selectedNode.latest_detection.label}</strong> (
                    {(selectedNode.latest_detection.confidence * 100).toFixed(1)}%)
                  </div>
                  <div style={{ fontSize: "0.85rem", color: "var(--muted)" }}>
                    {new Date(selectedNode.latest_detection.ts).toLocaleString()} · {selectedNode.latest_detection.hops} hops
                  </div>
                </>
              ) : (
                <div style={{ color: "var(--muted)" }}>No detections yet</div>
              )}
            </div>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void quickQuery(selectedNode.node_id)}
            >
              Query Node Status (Downlink)
            </button>
            {cmdMsg && <div className="badge badge-info">{cmdMsg}</div>}
          </div>
        )}
      </aside>
    </div>
  );
};
