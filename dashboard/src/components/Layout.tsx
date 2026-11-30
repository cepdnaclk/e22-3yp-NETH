import React, { useEffect, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { useTheme, type ThemeMode } from "../context/ThemeContext";
import type { GatewayStatusItem, NodeSummary } from "../types/api";
import { BrandMark } from "./BrandMark";

export type NavTab = "map" | "detections" | "gallery" | "analytics" | "planner" | "commands" | "admin";

interface LayoutProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  onOpenPalette: () => void;
  nodes: NodeSummary[];
  gateways: GatewayStatusItem[];
  unackAlertCount: number;
  children: React.ReactNode;
}

const TABS: Array<{ id: NavTab; label: string; keyHint: string; adminOnly?: boolean }> = [
  { id: "map", label: "Map", keyHint: "1" },
  { id: "detections", label: "Detections", keyHint: "2" },
  { id: "gallery", label: "Gallery", keyHint: "3" },
  { id: "analytics", label: "Analytics", keyHint: "4" },
  { id: "planner", label: "Retrievals", keyHint: "5" },
  { id: "commands", label: "Commands", keyHint: "6" },
  { id: "admin", label: "Admin", keyHint: "7", adminOnly: true },
];

export const Layout: React.FC<LayoutProps> = ({
  activeTab,
  onSelectTab,
  onOpenPalette,
  nodes,
  gateways,
  unackAlertCount,
  children,
}) => {
  const { user, logout, streamConnected } = useAuth();
  const { theme, setTheme } = useTheme();
  const [zuluTime, setZuluTime] = useState(() => new Date().toISOString().slice(11, 19));

  useEffect(() => {
    const id = window.setInterval(() => {
      setZuluTime(new Date().toISOString().slice(11, 19));
    }, 1000);
    return () => window.clearInterval(id);
  }, []);

  const visibleTabs = TABS.filter((t) => !t.adminOnly || user?.role === "SUPER_ADMIN");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName ?? "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        onOpenPalette();
        return;
      }
      const match = visibleTabs.find((t) => t.keyHint === e.key);
      if (match && !e.ctrlKey && !e.metaKey && !e.altKey) {
        onSelectTab(match.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [visibleTabs, onOpenPalette, onSelectTab]);

  const bufferedOrStale = gateways.filter((g) => g.buffer_depth > 0 || g.is_stale);
  const onlineCount = nodes.filter((n) => n.status === "online").length;

  return (
    <div className={activeTab === "map" ? "cop-shell" : "app-shell"}>
      <header className="hud-topbar">
        <div className="brand">
          <BrandMark size={14} />
          <span style={{ letterSpacing: "0.12em", fontSize: "0.85rem" }}>NETH</span>
          <span
            className="mono"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "0.35rem",
              fontSize: "0.7rem",
              color: streamConnected ? "var(--ok)" : "var(--warn)",
              textTransform: "uppercase",
              letterSpacing: "0.08em",
            }}
          >
            <span
              className="status-dot"
              style={{ backgroundColor: streamConnected ? "var(--ok)" : "var(--warn)" }}
            />
            {streamConnected ? "Live" : "Offline"}
          </span>
          <span className="mono" style={{ fontSize: "0.74rem", color: "var(--muted)", fontWeight: 400 }}>
            {onlineCount}/{nodes.length} · {zuluTime} UTC
          </span>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "0.45rem" }}>
          <button
            type="button"
            className="btn"
            aria-label="Open Command Palette"
            onClick={onOpenPalette}
            style={{ color: "var(--muted)" }}
          >
            <span className="mono" style={{ fontSize: "0.72rem" }}>⌘K</span>
            <span>Search</span>
          </button>

          <select
            aria-label="Theme mode"
            className="select"
            value={theme}
            onChange={(e) => setTheme(e.target.value as ThemeMode)}
          >
            <option value="dark">Dark</option>
            <option value="light">Light</option>
            <option value="sunlight">Sunlight</option>
          </select>

          {user && (
            <>
              <span style={{ fontSize: "0.8rem", color: "var(--muted)", padding: "0 0.25rem" }}>
                {user.name} · {user.role === "SUPER_ADMIN" ? "Admin" : "Ranger"}
              </span>
              <button type="button" className="btn" onClick={() => void logout()}>
                Sign out
              </button>
            </>
          )}
        </div>
      </header>

      {bufferedOrStale.length > 0 && (
        <div className="banner-warn" role="status">
          <span>Gateway buffer active:</span>
          {bufferedOrStale.map((g) => (
            <span key={g.gateway_id} className="mono">
              {g.gateway_id} · {g.buffer_depth} queued
              {g.is_stale ? " · offline" : ""}
            </span>
          ))}
        </div>
      )}

      <nav className="hud-modebar" aria-label="Primary navigation">
        {visibleTabs.map((tab) => (
          <button
            key={tab.id}
            type="button"
            aria-label={tab.label}
            className={`tab-btn ${activeTab === tab.id ? "active" : ""}`}
            onClick={() => onSelectTab(tab.id)}
          >
            <span>{tab.label}</span>
            {tab.id === "detections" && unackAlertCount > 0 ? (
              <span className="badge badge-danger mono">{unackAlertCount}</span>
            ) : null}
          </button>
        ))}
      </nav>

      <main className="main-content">{children}</main>
    </div>
  );
};
