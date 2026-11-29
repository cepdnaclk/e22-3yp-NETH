import React, { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import type { CommandItem, CommandSpec, NodeSummary } from "../types/api";

interface CommandsPanelProps {
  nodes: NodeSummary[];
}

export const CommandsPanel: React.FC<CommandsPanelProps> = ({ nodes }) => {
  const { lastEvent } = useAuth();
  const [specs, setSpecs] = useState<CommandSpec[]>([]);
  const [commands, setCommands] = useState<CommandItem[]>([]);
  const [nodeId, setNodeId] = useState(nodes[0]?.node_id ?? "");
  const [cmdType, setCmdType] = useState("QUERY_STATUS");
  const [intervalSec, setIntervalSec] = useState("900");
  const [paramHex, setParamHex] = useState("");
  const [gatewayId, setGatewayId] = useState("GW-01");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!nodeId && nodes.length > 0) setNodeId(nodes[0].node_id);
  }, [nodes, nodeId]);

  const loadData = useCallback(async () => {
    const [sp, list] = await Promise.all([
      apiClient.listSupportedCommands(),
      apiClient.listCommands(),
    ]);
    setSpecs(sp);
    setCommands(list);
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (lastEvent?.type === "command_update") {
      void loadData();
    }
  }, [lastEvent, loadData]);

  const handleDispatch = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const params: Record<string, unknown> = {};
    if (cmdType === "SET_HEARTBEAT") {
      params.interval_sec = Number(intervalSec);
    } else if (cmdType === "EXT_CUSTOM" && paramHex.trim()) {
      params.param_hex = paramHex.trim();
    }
    try {
      await apiClient.sendCommand({
        node_id: nodeId,
        type: cmdType,
        params,
        gateway_id: gatewayId,
      });
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed sending command");
    }
  };

  return (
    <div className="grid-2">
      <section className="card">
        <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>Send Downlink Command (FR-CMD-01..03)</h2>
        <form onSubmit={handleDispatch} style={{ display: "grid", gap: "0.75rem" }}>
          <label style={{ display: "grid", gap: "0.25rem" }}>
            <span>Target Node</span>
            <select
              className="select"
              value={nodeId}
              onChange={(e) => setNodeId(e.target.value)}
              required
            >
              {nodes.map((n) => (
                <option key={n.node_id} value={n.node_id}>
                  {n.node_id} ({n.status})
                </option>
              ))}
            </select>
          </label>
          <label style={{ display: "grid", gap: "0.25rem" }}>
            <span>Command</span>
            <select
              className="select"
              value={cmdType}
              onChange={(e) => setCmdType(e.target.value)}
            >
              {(specs.length > 0
                ? specs
                : [
                    { name: "QUERY_STATUS", code: 4, description: "Query node status" },
                    { name: "SET_HEARTBEAT", code: 3, description: "Set heartbeat cadence" },
                    { name: "SHUTDOWN", code: 2, description: "Shutdown" },
                    { name: "PERMA_SLEEP", code: 1, description: "Permanent sleep" },
                  ]
              ).map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name} — {s.description}
                </option>
              ))}
            </select>
          </label>
          {cmdType === "SET_HEARTBEAT" && (
            <label style={{ display: "grid", gap: "0.25rem" }}>
              <span>Heartbeat Interval (seconds, 60–86400)</span>
              <input
                className="input"
                type="number"
                min={60}
                max={86400}
                value={intervalSec}
                onChange={(e) => setIntervalSec(e.target.value)}
              />
            </label>
          )}
          {cmdType === "EXT_CUSTOM" && (
            <label style={{ display: "grid", gap: "0.25rem" }}>
              <span>Custom Payload Hex</span>
              <input
                className="input"
                value={paramHex}
                onChange={(e) => setParamHex(e.target.value)}
                placeholder="e.g. 01ff"
              />
            </label>
          )}
          <label style={{ display: "grid", gap: "0.25rem" }}>
            <span>Gateway</span>
            <input
              className="input"
              value={gatewayId}
              onChange={(e) => setGatewayId(e.target.value)}
            />
          </label>
          {error && <div className="badge badge-danger">{error}</div>}
          <button type="submit" className="btn btn-primary" disabled={!nodeId}>
            Dispatch Downlink Packet
          </button>
        </form>
      </section>

      <section className="card">
        <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>Downlink Ledger</h2>
        <table className="table">
          <thead>
            <tr>
              <th>Node</th>
              <th>Command</th>
              <th>Seq</th>
              <th>Status</th>
              <th>Hops</th>
            </tr>
          </thead>
          <tbody>
            {commands.map((c) => (
              <tr key={c.id}>
                <td>{c.node_id}</td>
                <td>{c.type}</td>
                <td>#{c.cmd_seq}</td>
                <td>
                  <span
                    className={`badge ${
                      c.status === "applied"
                        ? "badge-ok"
                        : c.status === "failed"
                        ? "badge-danger"
                        : "badge-warn"
                    }`}
                  >
                    {c.status}
                  </span>
                </td>
                <td>{c.hops ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
};
