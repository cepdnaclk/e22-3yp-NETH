import React, { useCallback, useEffect, useState } from "react";
import { apiClient } from "./api/client";
import { AdminView } from "./components/AdminView";
import { AnalyticsView } from "./components/AnalyticsView";
import { CommandPalette } from "./components/CommandPalette";
import { CommandsPanel } from "./components/CommandsPanel";
import { DetectionsAlertsView } from "./components/DetectionsAlertsView";
import { GalleryView } from "./components/GalleryView";
import { Layout, type NavTab } from "./components/Layout";
import { LiveMapView } from "./components/LiveMapView";
import { LoginView } from "./components/LoginView";
import { RetrievalPlannerView } from "./components/RetrievalPlannerView";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { ThemeProvider } from "./context/ThemeContext";
import type { AlertItem, GatewayStatusItem, NodeSummary } from "./types/api";

const AuthenticatedShell: React.FC = () => {
  const { user, loading, lastEvent } = useAuth();
  const [activeTab, setActiveTab] = useState<NavTab>("map");
  const [nodes, setNodes] = useState<NodeSummary[]>([]);
  const [gateways, setGateways] = useState<GatewayStatusItem[]>([]);
  const [openAlerts, setOpenAlerts] = useState<AlertItem[]>([]);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [focusedNodeId, setFocusedNodeId] = useState<string | null>(null);
  const [galleryNodeFilter, setGalleryNodeFilter] = useState<string | undefined>(undefined);
  const [commandNodeTarget, setCommandNodeTarget] = useState<string | undefined>(undefined);

  const refreshCore = useCallback(async () => {
    if (!user) return;
    const [n, g, alerts] = await Promise.all([
      apiClient.listNodes(),
      apiClient.listGateways(),
      apiClient.listAlerts(false),
    ]);
    setNodes(n);
    setGateways(g);
    setOpenAlerts(alerts);
  }, [user]);

  useEffect(() => {
    void refreshCore();
  }, [refreshCore]);

  useEffect(() => {
    if (!lastEvent) return;
    if (["gateway_status", "alert", "alert_ack"].includes(lastEvent.type)) {
      void refreshCore();
    }
  }, [lastEvent, refreshCore]);

  const handleAckFromCop = useCallback(
    async (alertId: number) => {
      await apiClient.acknowledgeAlert(alertId);
      await refreshCore();
    },
    [refreshCore]
  );

  if (loading) {
    return (
      <div className="auth-canvas">
        <span className="mono" style={{ color: "var(--muted)", fontSize: "0.78rem", letterSpacing: "0.1em", textTransform: "uppercase" }}>
          NETH · Initializing…
        </span>
      </div>
    );
  }
  if (!user) {
    return <LoginView />;
  }

  return (
    <Layout
      activeTab={activeTab}
      onSelectTab={setActiveTab}
      onOpenPalette={() => setPaletteOpen(true)}
      nodes={nodes}
      gateways={gateways}
      unackAlertCount={openAlerts.length}
    >
      {activeTab === "map" && (
        <LiveMapView
          nodes={nodes}
          gateways={gateways}
          openAlerts={openAlerts}
          focusedNodeId={focusedNodeId}
          onSelectFocusNode={setFocusedNodeId}
          onRefreshNodes={refreshCore}
          onInspectNodeImages={(nid) => {
            setGalleryNodeFilter(nid);
            setActiveTab("gallery");
          }}
          onTaskNode={(nid) => {
            setCommandNodeTarget(nid);
            setActiveTab("commands");
          }}
          onAckAlert={handleAckFromCop}
        />
      )}
      {activeTab === "detections" && <DetectionsAlertsView onAlertsChanged={refreshCore} />}
      {activeTab === "gallery" && <GalleryView initialNodeId={galleryNodeFilter} />}
      {activeTab === "analytics" && <AnalyticsView nodes={nodes} />}
      {activeTab === "planner" && <RetrievalPlannerView />}
      {activeTab === "commands" && (
        <CommandsPanel nodes={nodes} initialNodeId={commandNodeTarget} />
      )}
      {activeTab === "admin" && user.role === "SUPER_ADMIN" && <AdminView />}

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        nodes={nodes}
        canAccessAdmin={user.role === "SUPER_ADMIN"}
        onSelectTab={setActiveTab}
        onSelectNode={(nid) => {
          setFocusedNodeId(nid);
          setActiveTab("map");
        }}
      />
    </Layout>
  );
};

export const App: React.FC = () => (
  <ThemeProvider>
    <AuthProvider>
      <AuthenticatedShell />
    </AuthProvider>
  </ThemeProvider>
);

export default App;
