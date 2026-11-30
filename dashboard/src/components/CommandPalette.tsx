import React, { useEffect, useMemo, useState } from "react";
import type { NodeSummary } from "../types/api";
import type { NavTab } from "./Layout";

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  nodes: NodeSummary[];
  canAccessAdmin: boolean;
  onSelectTab: (tab: NavTab) => void;
  onSelectNode: (nodeId: string) => void;
}

const VIEW_ENTRIES: Array<{ id: NavTab; label: string; hint: string; adminOnly?: boolean }> = [
  { id: "map", label: "Map", hint: "Reserve map & node inspector" },
  { id: "detections", label: "Detections", hint: "Live detections & alerts" },
  { id: "gallery", label: "Gallery", hint: "Photos & classification review" },
  { id: "analytics", label: "Analytics", hint: "Telemetry & species trends" },
  { id: "planner", label: "Retrievals", hint: "SD retrieval priority queue" },
  { id: "commands", label: "Commands", hint: "Remote node commands" },
  { id: "admin", label: "Admin", hint: "Users, policies & system health", adminOnly: true },
];

export const CommandPalette: React.FC<CommandPaletteProps> = ({
  open,
  onClose,
  nodes,
  canAccessAdmin,
  onSelectTab,
  onSelectNode,
}) => {
  const [query, setQuery] = useState("");

  useEffect(() => {
    if (!open) setQuery("");
  }, [open]);

  const filteredViews = useMemo(() => {
    const q = query.trim().toLowerCase();
    return VIEW_ENTRIES.filter((v) => !v.adminOnly || canAccessAdmin).filter(
      (v) => !q || v.label.toLowerCase().includes(q) || v.hint.toLowerCase().includes(q)
    );
  }, [query, canAccessAdmin]);

  const filteredNodes = useMemo(() => {
    const q = query.trim().toLowerCase();
    return nodes
      .filter(
        (n) =>
          !q ||
          n.node_id.toLowerCase().includes(q) ||
          n.status.toLowerCase().includes(q) ||
          (n.latest_detection?.label ?? "").toLowerCase().includes(q)
      )
      .slice(0, 12);
  }, [nodes, query]);

  if (!open) return null;

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Command Palette"
      onClick={onClose}
    >
      <div
        className="modal-card"
        style={{ maxWidth: 540, display: "grid", gap: "0.65rem" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span className="hud-label">Quick Jump</span>
          <button type="button" className="btn" onClick={onClose}>
            Esc
          </button>
        </div>

        <input
          autoFocus
          className="input"
          aria-label="Search entities or views"
          placeholder="Search nodes, species, or views..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") onClose();
          }}
        />

        <div style={{ maxHeight: 340, overflowY: "auto", display: "grid", gap: "0.6rem" }}>
          <div>
            <div className="hud-label" style={{ marginBottom: "0.3rem" }}>
              Views
            </div>
            <div style={{ display: "grid", gap: "0.25rem" }}>
              {filteredViews.map((v) => (
                <button
                  key={v.id}
                  type="button"
                  className="entity-row"
                  style={{ border: "1px solid var(--border)", borderRadius: 3 }}
                  onClick={() => {
                    onSelectTab(v.id);
                    onClose();
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <span style={{ fontWeight: 500 }}>{v.label}</span>
                    <span style={{ fontSize: "0.76rem", color: "var(--muted)" }}>{v.hint}</span>
                  </div>
                </button>
              ))}
            </div>
          </div>

          {filteredNodes.length > 0 && (
            <div>
              <div className="hud-label" style={{ marginBottom: "0.3rem" }}>
                Nodes ({filteredNodes.length})
              </div>
              <div style={{ display: "grid", gap: "0.25rem" }}>
                {filteredNodes.map((n) => (
                  <button
                    key={n.node_id}
                    type="button"
                    className="entity-row"
                    style={{ border: "1px solid var(--border)", borderRadius: 3 }}
                    onClick={() => {
                      onSelectNode(n.node_id);
                      onClose();
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <strong className="mono">{n.node_id}</strong>
                      <span className="mono" style={{ fontSize: "0.76rem", color: "var(--muted)" }}>
                        {n.status} · {n.battery_pct}% bat · {n.storage_pct}% SD
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
