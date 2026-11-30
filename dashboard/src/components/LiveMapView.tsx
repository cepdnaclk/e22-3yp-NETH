import React, { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import type { AlertItem, GatewayStatusItem, NodeSummary } from "../types/api";

interface LiveMapViewProps {
  nodes: NodeSummary[];
  gateways: GatewayStatusItem[];
  openAlerts: AlertItem[];
  focusedNodeId: string | null;
  onSelectFocusNode: (nodeId: string | null) => void;
  onRefreshNodes: () => Promise<void>;
  onInspectNodeImages: (nodeId: string) => void;
  onTaskNode: (nodeId: string) => void;
  onAckAlert: (alertId: number) => Promise<void>;
}

export function nodeMarkerColor(node: NodeSummary): string {
  if (node.status === "offline") return "#b91c1c";
  if (node.status === "sleeping") return "#64748b";
  if (node.battery_pct < 15) return "#dc2626";
  if (node.battery_pct < 30) return "#d97706";
  return "#16a34a";
}

function meterColor(value: number, invert = false): string {
  const effective = invert ? 100 - value : value;
  if (effective < 20) return "var(--danger)";
  if (effective < 40) return "var(--warn)";
  return "var(--ok)";
}

export const LiveMapView: React.FC<LiveMapViewProps> = ({
  nodes,
  gateways,
  openAlerts,
  focusedNodeId,
  onSelectFocusNode,
  onRefreshNodes,
  onInspectNodeImages,
  onTaskNode,
  onAckAlert,
}) => {
  const { lastEvent } = useAuth();
  const mapElRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerGroupRef = useRef<L.LayerGroup | null>(null);

  const [selectedId, setSelectedId] = useState<string | null>(focusedNodeId);
  const [pulsingNodeId, setPulsingNodeId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<"ALL" | "ONLINE" | "WARN" | "OFFLINE">("ALL");
  const [showMeshLinks, setShowMeshLinks] = useState(true);
  const [cmdMsg, setCmdMsg] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState(false);

  useEffect(() => {
    if (focusedNodeId) {
      setSelectedId(focusedNodeId);
    }
  }, [focusedNodeId]);

  const selectedNode = useMemo(
    () => nodes.find((n) => n.node_id === selectedId) ?? nodes[0] ?? null,
    [nodes, selectedId]
  );

  const filteredRoster = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return nodes.filter((n) => {
      if (q) {
        const hay = `${n.node_id} ${n.latest_detection?.label ?? ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (statusFilter === "ONLINE") return n.status === "online" && n.battery_pct >= 30;
      if (statusFilter === "WARN") return n.battery_pct < 30 || n.storage_pct >= 80;
      if (statusFilter === "OFFLINE") return n.status === "offline";
      return true;
    });
  }, [nodes, searchQuery, statusFilter]);

  const systemAlerts = useMemo(
    () => openAlerts.filter((a) => a.type !== "DETECTION").slice(0, 5),
    [openAlerts]
  );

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
    const map = L.map(mapElRef.current).setView([6.46, 80.88], 11);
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

    const geoNodes = nodes.filter((n) => n.lat !== 0 || n.lng !== 0);
    if (showMeshLinks && geoNodes.length >= 2 && typeof L.polyline === "function") {
      const anchor = geoNodes.reduce((a, b) =>
        (a.latest_climate?.hops ?? 0) <= (b.latest_climate?.hops ?? 0) ? a : b
      );
      for (const node of geoNodes) {
        if (node.node_id === anchor.node_id) continue;
        L.polyline(
          [
            [anchor.lat, anchor.lng],
            [node.lat, node.lng],
          ],
          {
            color: "#d8a354",
            weight: 1.3,
            opacity: 0.4,
            dashArray: "4 6",
          }
        ).addTo(group);
      }
    }

    for (const node of geoNodes) {
      const color = nodeMarkerColor(node);
      const isLocked = selectedNode?.node_id === node.node_id;
      const isPulse = pulsingNodeId === node.node_id;

      if (typeof L.divIcon === "function" && typeof L.marker === "function") {
        const icon = L.divIcon({
          className: "",
          iconSize: [22, 22],
          iconAnchor: [11, 11],
          html: `<div class="tactical-reticle ${isLocked ? "locked" : ""} ${
            isPulse ? "pulsing" : ""
          }"><div class="core" style="background:${color}"></div></div>`,
        });
        const marker = L.marker([node.lat, node.lng], { icon });
        marker.bindTooltip(`${node.node_id} · ${node.battery_pct}% bat · ${node.storage_pct}% SD`);
        marker.on("click", () => {
          setSelectedId(node.node_id);
          onSelectFocusNode(node.node_id);
        });
        marker.addTo(group);
      } else {
        const circle = L.circleMarker([node.lat, node.lng], {
          radius: isPulse ? 13 : 8,
          color: isPulse ? "#d45b5b" : "#d8a354",
          weight: isLocked ? 3 : 1.5,
          fillColor: color,
          fillOpacity: 0.9,
        });
        circle.bindTooltip(`${node.node_id} (${node.battery_pct}%)`);
        circle.on("click", () => {
          setSelectedId(node.node_id);
          onSelectFocusNode(node.node_id);
        });
        circle.addTo(group);
      }
    }
  }, [nodes, selectedNode, pulsingNodeId, showMeshLinks, onSelectFocusNode]);

  const selectEntity = (node: NodeSummary) => {
    setSelectedId(node.node_id);
    onSelectFocusNode(node.node_id);
    if (mapRef.current && (node.lat !== 0 || node.lng !== 0)) {
      mapRef.current.setView([node.lat, node.lng], 13);
    }
  };

  const quickQuery = async (nodeId: string) => {
    setCmdMsg(null);
    setBusyAction(true);
    try {
      await apiClient.sendCommand({ node_id: nodeId, type: "QUERY_STATUS", params: {} });
      setCmdMsg(`Status query sent to ${nodeId}`);
    } catch (err) {
      setCmdMsg(err instanceof Error ? err.message : "Failed sending command");
    } finally {
      setBusyAction(false);
    }
  };

  const quickCompleteRetrieval = async (nodeId: string) => {
    setCmdMsg(null);
    setBusyAction(true);
    try {
      await apiClient.completeRetrieval(nodeId, "Retrieved from map panel");
      await onRefreshNodes();
      setCmdMsg(`Retrieval recorded for ${nodeId}`);
    } catch (err) {
      setCmdMsg(err instanceof Error ? err.message : "Retrieval update failed");
    } finally {
      setBusyAction(false);
    }
  };

  const activeGw = gateways[0];

  return (
    <div className="cop-grid">
      {/* Left Rail: Nodes & Layers */}
      <section className="hud-panel cop-pane" aria-label="Node list" style={{ padding: 0 }}>
        <div style={{ padding: "0.65rem", borderBottom: "1px solid var(--border)", display: "grid", gap: "0.45rem" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="hud-label">Nodes ({filteredRoster.length})</span>
            <button
              type="button"
              className="btn"
              aria-label="Refresh Nodes"
              style={{ minHeight: 26, padding: "0.15rem 0.5rem", fontSize: "0.75rem" }}
              onClick={() => void onRefreshNodes()}
            >
              Refresh
            </button>
          </div>
          <input
            className="input"
            placeholder="Search nodes..."
            aria-label="Search nodes"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          <div style={{ display: "flex", gap: "0.25rem", flexWrap: "wrap" }}>
            {(
              [
                ["ALL", "All"],
                ["ONLINE", "Online"],
                ["WARN", "Warning"],
                ["OFFLINE", "Offline"],
              ] as const
            ).map(([code, label]) => (
              <button
                key={code}
                type="button"
                className={`btn ${statusFilter === code ? "btn-primary" : ""}`}
                style={{ padding: "0.15rem 0.45rem", minHeight: 24, fontSize: "0.72rem" }}
                onClick={() => setStatusFilter(code)}
              >
                {label}
              </button>
            ))}
            <button
              type="button"
              className={`btn ${showMeshLinks ? "btn-primary" : ""}`}
              style={{ padding: "0.15rem 0.45rem", minHeight: 24, fontSize: "0.72rem", marginLeft: "auto" }}
              onClick={() => setShowMeshLinks((s) => !s)}
            >
              Mesh
            </button>
          </div>
        </div>

        <div className="cop-scroll">
          {filteredRoster.map((n) => {
            const isSelected = selectedNode?.node_id === n.node_id;
            const isPulse = pulsingNodeId === n.node_id;
            return (
              <button
                key={n.node_id}
                type="button"
                className={`entity-row ${isSelected ? "selected" : ""}`}
                onClick={() => selectEntity(n)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem" }}>
                    <span
                      style={{
                        width: 7,
                        height: 7,
                        borderRadius: "50%",
                        backgroundColor: nodeMarkerColor(n),
                        display: "inline-block",
                      }}
                    />
                    <strong className="mono">{n.node_id}</strong>
                    {isPulse && <span className="badge badge-danger">New</span>}
                  </span>
                  <span className="mono" style={{ fontSize: "0.72rem", color: "var(--muted)" }}>
                    {n.latest_climate?.hops ?? 0}h · {n.status}
                  </span>
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "0.5rem" }}>
                  <div>
                    <div className="mono" style={{ fontSize: "0.7rem", color: "var(--muted)" }}>
                      Bat {n.battery_pct}%
                    </div>
                    <div className="meter-track">
                      <div
                        className="meter-fill"
                        style={{ width: `${n.battery_pct}%`, backgroundColor: meterColor(n.battery_pct) }}
                      />
                    </div>
                  </div>
                  <div>
                    <div className="mono" style={{ fontSize: "0.7rem", color: "var(--muted)" }}>
                      SD {n.storage_pct}%
                    </div>
                    <div className="meter-track">
                      <div
                        className="meter-fill"
                        style={{ width: `${n.storage_pct}%`, backgroundColor: meterColor(n.storage_pct, true) }}
                      />
                    </div>
                  </div>
                </div>
              </button>
            );
          })}
          {filteredRoster.length === 0 && (
            <div style={{ padding: "0.85rem", color: "var(--muted)" }}>
              No nodes match filter.
            </div>
          )}
        </div>
      </section>

      {/* Center Map */}
      <section className="map-viewport-wrap" aria-label="Reserve map">
        {activeGw && (
          <div className="map-hud-overlay mono" style={{ top: 10, right: 10 }}>
            {activeGw.gateway_id} · SF{activeGw.spreading_factor ?? 9} · {activeGw.band_mhz ?? 923} MHz
          </div>
        )}
        {selectedNode && (
          <div className="map-hud-overlay mono" style={{ bottom: 10, left: 10 }}>
            {selectedNode.node_id} · {selectedNode.lat.toFixed(5)}, {selectedNode.lng.toFixed(5)}
          </div>
        )}
        <div ref={mapElRef} className="map-container" aria-label="Reserve Leaflet Map" />
      </section>

      {/* Right Rail: Node Inspector */}
      <aside className="hud-panel cop-pane" aria-label="Node inspector" style={{ padding: "0.85rem", gap: "0.65rem" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span className="hud-label">Inspector</span>
          {selectedNode && (
            <span
              className={`badge ${
                selectedNode.status === "online"
                  ? "badge-ok"
                  : selectedNode.status === "offline"
                  ? "badge-danger"
                  : "badge-info"
              }`}
            >
              {selectedNode.status}
            </span>
          )}
        </div>

        <div className="cop-scroll" style={{ display: "grid", gap: "0.65rem", alignContent: "start" }}>
          {!selectedNode ? (
            <p style={{ color: "var(--muted)" }}>No nodes registered yet.</p>
          ) : (
            <>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
                <strong className="mono" style={{ fontSize: "1.05rem" }}>
                  {selectedNode.node_id}
                </strong>
                <span className="mono" style={{ fontSize: "0.75rem", color: "var(--muted)" }}>
                  {selectedNode.lat.toFixed(5)}, {selectedNode.lng.toFixed(5)}
                </span>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "0.5rem" }}>
                <div className="telemetry-cell">
                  <div className="hud-label">Battery</div>
                  <div className="mono" style={{ fontWeight: 600, margin: "0.2rem 0" }}>
                    {selectedNode.battery_pct}%
                  </div>
                  <div className="meter-track">
                    <div
                      className="meter-fill"
                      style={{
                        width: `${selectedNode.battery_pct}%`,
                        backgroundColor: meterColor(selectedNode.battery_pct),
                      }}
                    />
                  </div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">Storage</div>
                  <div className="mono" style={{ fontWeight: 600, margin: "0.2rem 0" }}>
                    {selectedNode.storage_pct}%
                  </div>
                  <div className="meter-track">
                    <div
                      className="meter-fill"
                      style={{
                        width: `${selectedNode.storage_pct}%`,
                        backgroundColor: meterColor(selectedNode.storage_pct, true),
                      }}
                    />
                  </div>
                </div>
              </div>

              <div className="telemetry-grid-3">
                <div className="telemetry-cell">
                  <div className="hud-label">Temp</div>
                  <div className="mono">{selectedNode.latest_climate?.temp_c ?? "—"} °C</div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">Humidity</div>
                  <div className="mono">{selectedNode.latest_climate?.humidity_pct ?? "—"} %</div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">Pressure</div>
                  <div className="mono">{selectedNode.latest_climate?.pressure_hpa ?? "—"} hPa</div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">RSSI</div>
                  <div className="mono">{selectedNode.latest_climate?.rssi_dbm ?? "—"} dBm</div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">SNR</div>
                  <div className="mono">{selectedNode.latest_climate?.snr_db ?? "—"} dB</div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">Hops</div>
                  <div className="mono">{selectedNode.latest_climate?.hops ?? 0}</div>
                </div>
              </div>

              <div style={{ fontSize: "0.76rem", color: "var(--muted)" }}>
                Last seen:{" "}
                <span className="mono">
                  {selectedNode.last_heartbeat_at
                    ? new Date(selectedNode.last_heartbeat_at).toLocaleString()
                    : "Never"}
                </span>
              </div>

              <div className="telemetry-cell" style={{ borderColor: "var(--border-strong)" }}>
                <div className="hud-label">Latest Detection</div>
                {selectedNode.latest_detection ? (
                  <>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: "0.25rem" }}>
                      <strong>{selectedNode.latest_detection.label}</strong>
                      <span className="mono badge badge-info">
                        {(selectedNode.latest_detection.confidence * 100).toFixed(1)}%
                      </span>
                    </div>
                    <div className="meter-track" style={{ marginTop: "0.3rem" }}>
                      <div
                        className="meter-fill"
                        style={{
                          width: `${selectedNode.latest_detection.confidence * 100}%`,
                          backgroundColor: "var(--accent)",
                        }}
                      />
                    </div>
                    <div className="mono" style={{ fontSize: "0.72rem", color: "var(--muted)", marginTop: "0.25rem" }}>
                      {new Date(selectedNode.latest_detection.ts).toLocaleString()} · {selectedNode.latest_detection.hops} hops
                    </div>
                  </>
                ) : (
                  <div style={{ color: "var(--muted)", marginTop: "0.2rem" }}>None recorded</div>
                )}
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "0.4rem" }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busyAction}
                  onClick={() => void quickQuery(selectedNode.node_id)}
                >
                  Query Status
                </button>
                <button
                  type="button"
                  className="btn"
                  disabled={busyAction}
                  onClick={() => void quickCompleteRetrieval(selectedNode.node_id)}
                >
                  Mark Retrieved
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => onInspectNodeImages(selectedNode.node_id)}
                >
                  Photos
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => onTaskNode(selectedNode.node_id)}
                >
                  Commands
                </button>
              </div>
              {cmdMsg && <div className="badge badge-info">{cmdMsg}</div>}
            </>
          )}

          {systemAlerts.length > 0 && (
            <div style={{ borderTop: "1px solid var(--border)", paddingTop: "0.55rem", display: "grid", gap: "0.35rem" }}>
              <div className="hud-label">Alerts ({systemAlerts.length})</div>
              {systemAlerts.map((a) => (
                <div
                  key={a.id}
                  style={{
                    padding: "0.4rem 0.5rem",
                    background: "var(--surface-alt)",
                    border: "1px solid var(--border)",
                    borderRadius: 3,
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: "0.4rem",
                    fontSize: "0.77rem",
                  }}
                >
                  <div>
                    <span className={`badge ${a.severity === "critical" ? "badge-danger" : "badge-warn"}`}>
                      {a.type}
                    </span>
                    <div style={{ marginTop: "0.15rem" }}>{a.message}</div>
                  </div>
                  <button
                    type="button"
                    className="btn"
                    style={{ minHeight: 24, padding: "0.1rem 0.45rem" }}
                    onClick={() => void onAckAlert(a.id)}
                  >
                    Ack
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
};
