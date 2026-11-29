import React from "react";
import { useAuth } from "../context/AuthContext";
import { useTheme, type ThemeMode } from "../context/ThemeContext";
import type { GatewayStatusItem } from "../types/api";

export type NavTab = "map" | "detections" | "gallery" | "analytics" | "planner" | "commands" | "admin";

interface LayoutProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  gateways: GatewayStatusItem[];
  unackAlertCount: number;
  children: React.ReactNode;
}

const TABS: Array<{ id: NavTab; label: string; adminOnly?: boolean }> = [
  { id: "map", label: "Live Map" },
  { id: "detections", label: "Detections & Alerts" },
  { id: "gallery", label: "Gallery" },
  { id: "analytics", label: "Analytics" },
  { id: "planner", label: "Retrieval Planner" },
  { id: "commands", label: "Commands" },
  { id: "admin", label: "Admin", adminOnly: true },
];

export const Layout: React.FC<LayoutProps> = ({
  activeTab,
  onSelectTab,
  gateways,
  unackAlertCount,
  children,
}) => {
  const { user, logout, streamConnected } = useAuth();
  const { theme, setTheme } = useTheme();

  const bufferedOrStale = gateways.filter((g) => g.buffer_depth > 0 || g.is_stale);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span>NETH · Wildlife Telemetry Hub</span>
          <span className={`badge ${streamConnected ? "badge-ok" : "badge-warn"}`}>
            {streamConnected ? "LIVE SSE" : "POLLING"}
          </span>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "0.5rem" }}>
          <label style={{ display: "flex", alignItems: "center", gap: "0.35rem", fontSize: "0.85rem" }}>
            <span>Contrast:</span>
            <select
              aria-label="Theme mode"
              className="select"
              value={theme}
              onChange={(e) => setTheme(e.target.value as ThemeMode)}
            >
              <option value="light">Light</option>
              <option value="dark">Dark</option>
              <option value="sunlight">Sunlight High-Contrast</option>
            </select>
          </label>
          {user && (
            <>
              <span className="badge badge-info">
                {user.name} ({user.role})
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
          <span>Gateway Offline Buffer / Relay Warning (FR-BUF-03):</span>
          {bufferedOrStale.map((g) => (
            <span key={g.gateway_id}>
              {g.gateway_id} — buffer depth: {g.buffer_depth}
              {g.is_stale ? " (STALE / OFFLINE)" : ""}
            </span>
          ))}
        </div>
      )}

      <nav className="nav-tabs" aria-label="Primary navigation">
        {TABS.filter((t) => !t.adminOnly || user?.role === "SUPER_ADMIN").map((tab) => (
          <button
            key={tab.id}
            type="button"
            className={`tab-btn ${activeTab === tab.id ? "active" : ""}`}
            onClick={() => onSelectTab(tab.id)}
          >
            {tab.label}
            {tab.id === "detections" && unackAlertCount > 0 ? ` (${unackAlertCount})` : ""}
          </button>
        ))}
      </nav>

      <main className="main-content">{children}</main>
    </div>
  );
};
