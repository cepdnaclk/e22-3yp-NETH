import React, { useCallback, useEffect, useState } from "react";
import { apiClient } from "./api/client";
import { AdminView } from "./components/AdminView";
import { AnalyticsView } from "./components/AnalyticsView";
import { CommandsPanel } from "./components/CommandsPanel";
import { DetectionsAlertsView } from "./components/DetectionsAlertsView";
import { GalleryView } from "./components/GalleryView";
import { Layout, type NavTab } from "./components/Layout";
import { LiveMapView } from "./components/LiveMapView";
import { LoginView } from "./components/LoginView";
import { RetrievalPlannerView } from "./components/RetrievalPlannerView";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { ThemeProvider } from "./context/ThemeContext";
import type { GatewayStatusItem, NodeSummary } from "./types/api";

const AuthenticatedShell: React.FC = () => {
  const { user, loading, lastEvent } = useAuth();
  const [activeTab, setActiveTab] = useState<NavTab>("map");
  const [nodes, setNodes] = useState<NodeSummary[]>([]);
  const [gateways, setGateways] = useState<GatewayStatusItem[]>([]);
  const [unackCount, setUnackCount] = useState(0);

  const refreshCore = useCallback(async () => {
    if (!user) return;
    const [n, g, alerts] = await Promise.all([
      apiClient.listNodes(),
      apiClient.listGateways(),
      apiClient.listAlerts(false),
    ]);
    setNodes(n);
    setGateways(g);
    setUnackCount(alerts.length);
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

  if (loading) {
    return (
      <div className="app-shell" style={{ justifyContent: "center", alignItems: "center" }}>
        Loading NETH Dashboard...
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
      gateways={gateways}
      unackAlertCount={unackCount}
    >
      {activeTab === "map" && <LiveMapView nodes={nodes} onRefreshNodes={refreshCore} />}
      {activeTab === "detections" && <DetectionsAlertsView onAlertsChanged={refreshCore} />}
      {activeTab === "gallery" && <GalleryView />}
      {activeTab === "analytics" && <AnalyticsView nodes={nodes} />}
      {activeTab === "planner" && <RetrievalPlannerView />}
      {activeTab === "commands" && <CommandsPanel nodes={nodes} />}
      {activeTab === "admin" && user.role === "SUPER_ADMIN" && <AdminView />}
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
