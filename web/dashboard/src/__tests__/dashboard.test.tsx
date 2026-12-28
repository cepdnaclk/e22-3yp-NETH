import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { apiClient } from "../api/client";
import { nodeMarkerColor } from "../components/LiveMapView";
import type { NodeSummary } from "../types/api";

// Lightweight Leaflet mock for jsdom
vi.mock("leaflet", () => {
  const mkLayer = () => ({
    addTo() { return this; },
    clearLayers() {},
    bindTooltip() { return this; },
    on() { return this; },
  });
  return {
    default: {
      map: () => ({
        setView() { return this; },
        remove() {},
      }),
      tileLayer: mkLayer,
      layerGroup: mkLayer,
      circleMarker: mkLayer,
      marker: mkLayer,
      polyline: mkLayer,
      divIcon: () => ({}),
    },
  };
});

// Mock Chart.js React wrappers cleanly
vi.mock("react-chartjs-2", () => ({
  Line: () => <div data-testid="chart-line" />,
  Bar: () => <div data-testid="chart-bar" />,
}));

function jsonResp(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("NETH React 18 Dashboard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    apiClient.setAccessToken(null);
    document.documentElement.dataset.theme = "light";
  });

  it("computes battery/status node marker colors accurately", () => {
    const base: NodeSummary = {
      node_id: "CAM-01",
      type: "camera",
      lat: 7.25,
      lng: 80.59,
      status: "online",
      battery_pct: 80,
      storage_pct: 40,
      last_heartbeat_at: null,
      heartbeat_cadence_sec: 900,
      latest_climate: null,
      latest_detection: null,
    };
    expect(nodeMarkerColor(base)).toBe("#16a34a");
    expect(nodeMarkerColor({ ...base, battery_pct: 22 })).toBe("#d97706");
    expect(nodeMarkerColor({ ...base, battery_pct: 10 })).toBe("#dc2626");
    expect(nodeMarkerColor({ ...base, status: "offline" })).toBe("#b91c1c");
    expect(nodeMarkerColor({ ...base, status: "sleeping" })).toBe("#64748b");
  });

  it("supports password Sign in, OIDC button, sunlight theme, gateway buffer banner, and Ranger workflows", async () => {
    let ackCalled = false;
    let retrievalCompleted = false;
    let labelCorrected = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url.endsWith("/api/v1/auth/refresh")) return jsonResp({ detail: "none" }, 401);
      if (url.endsWith("/api/v1/auth/providers")) {
        return jsonResp({ password: true, oidc_enabled: true, oidc_provider_name: "Google" });
      }
      if (url.endsWith("/api/v1/auth/token")) {
        return jsonResp({
          access_token: "jwt-ranger",
          token_type: "bearer",
          expires_in: 900,
          refresh_token: "rt-1",
          user: { id: "u-r1", email: "ranger@dwc.lk", name: "Ranger One", role: "RANGER", is_active: true },
        });
      }
      if (url.endsWith("/api/v1/auth/stream-ticket")) return jsonResp({ ticket: "st-1", expires_in: 30 });
      if (url.endsWith("/api/v1/nodes")) {
        return jsonResp([
          {
            node_id: "CAM-01",
            type: "camera",
            lat: 7.255,
            lng: 80.595,
            status: "online",
            battery_pct: 78,
            storage_pct: 89,
            last_heartbeat_at: "2026-11-29T10:00:00Z",
            heartbeat_cadence_sec: 900,
            latest_climate: { temp_c: 27.1, humidity_pct: 74, pressure_hpa: 1010, photo_count: 5, hops: 1, rssi_dbm: -80, snr_db: 7 },
            latest_detection: { id: 1, label: "elephas_maximus", confidence: 0.94, ts: "2026-11-29T10:01:00Z", hops: 1 },
          },
        ]);
      }
      if (url.endsWith("/api/v1/gateways/status")) {
        return jsonResp([
          {
            gateway_id: "GW-01",
            last_seen_at: "2026-11-29T10:02:00Z",
            is_stale: false,
            buffer_depth: 7,
            broker_lag_ms: 12,
            rssi_dbm: -82,
            snr_db: 7.5,
            spreading_factor: 9,
            band_mhz: 923,
            rx_ok_count: 100,
            rx_quarantine_count: 0,
          },
        ]);
      }
      if (url.startsWith("/api/v1/alerts")) {
        if (method === "POST") {
          ackCalled = true;
          return jsonResp({ id: 10, ack_by: "u-r1", ack_at: "2026-11-29T10:03:00Z" });
        }
        return jsonResp(
          ackCalled
            ? []
            : [
                {
                  id: 10,
                  node_id: "CAM-01",
                  gateway_id: null,
                  type: "STORAGE_NEAR_FULL",
                  severity: "warning",
                  message: "Node CAM-01 SD storage at 89%",
                  created_at: "2026-11-29T10:00:00Z",
                  ack_by: null,
                  ack_by_email: null,
                  ack_at: null,
                },
              ]
        );
      }
      if (url.startsWith("/api/v1/detections")) {
        return jsonResp([
          {
            id: 1,
            node_id: "CAM-01",
            ts: "2026-11-29T10:01:00Z",
            gateway_received_at: "2026-11-29T10:01:01Z",
            ingested_at: "2026-11-29T10:01:01Z",
            label: "elephas_maximus",
            confidence: 0.94,
            hops: 1,
            rssi_dbm: -80,
            snr_db: 7,
          },
        ]);
      }
      if (url.startsWith("/api/v1/planner/retrievals")) {
        if (method === "POST") {
          retrievalCompleted = true;
          return jsonResp({ status: "completed" });
        }
        return jsonResp([
          {
            node_id: "CAM-01",
            priority_score: retrievalCompleted ? 0 : 88.5,
            storage_pct: 89,
            effective_storage_pct: retrievalCompleted ? 0 : 89,
            capture_rate_per_hour: 6.0,
            storage_growth_pct_per_hour: 5.0,
            estimated_hours_until_full: retrievalCompleted ? null : 2.2,
            battery_pct: 78,
            lat: 7.255,
            lng: 80.595,
            status: "online",
            last_heartbeat_at: "2026-11-29T10:00:00Z",
            retrieval_reset_at: null,
          },
        ]);
      }
      if (url.startsWith("/api/v1/images/starred-categories")) return jsonResp([]);
      if (url.endsWith("/classification") && method === "PATCH") {
        labelCorrected = true;
        return jsonResp({ label: "leopard", source: "human", edge_label: "elephas_maximus" });
      }
      if (url.includes("/thumbnail") || url.includes("/original")) {
        return new Response(new Blob(["img"]), { status: 200 });
      }
      if (url.startsWith("/api/v1/images")) {
        return jsonResp({
          total: 1,
          limit: 12,
          offset: 0,
          items: [
            {
              id: "img-1",
              node_id: "CAM-01",
              captured_at: "2026-11-29T10:01:00Z",
              ingested_at: "2026-11-29T10:05:00Z",
              checksum_sha256: "abc",
              mime_type: "image/jpeg",
              size_bytes: 1024,
              width: 640,
              height: 480,
              tier: "warm",
              starred: false,
              thumbnail_url: "/api/v1/images/img-1/thumbnail",
              original_url: "/api/v1/images/img-1/original",
              context: { battery_pct: 78, temp_c: 27.1, humidity_pct: 74, pressure_hpa: 1010, lat: 7.255, lng: 80.595 },
              classification: {
                label: labelCorrected ? "leopard" : "elephas_maximus",
                confidence: 0.94,
                source: labelCorrected ? "human" : "edge",
                edge_label: "elephas_maximus",
                edge_confidence: 0.94,
                corrected_by: null,
                corrected_at: null,
              },
            },
          ],
        });
      }
      if (url.startsWith("/api/v1/analytics/trends")) {
        return jsonResp({ nodes: [], capture_frequency: [], species_frequency: [] });
      }
      if (url.endsWith("/api/v1/commands/supported")) {
        return jsonResp([
          { name: "QUERY_STATUS", code: 4, description: "Query node status" },
          { name: "SET_HEARTBEAT", code: 3, description: "Update cadence" },
        ]);
      }
      if (url.endsWith("/api/v1/commands")) {
        if (method === "POST") {
          return jsonResp({
            id: "cmd-1",
            cmd_seq: 11,
            node_id: "CAM-01",
            gateway_id: "GW-01",
            type: "SET_HEARTBEAT",
            params: { interval_sec: 300 },
            status: "pending",
            hops: null,
            issued_by: "u-r1",
            sent_at: "2026-11-29T10:06:00Z",
            ack_at: null,
          }, 201);
        }
        return jsonResp([]);
      }
      return jsonResp({});
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    // Login screen with minimalist copy and OIDC button visible (no OAuth2 jargon)
    await waitFor(() => expect(screen.getByText(/Continue with Google/i)).toBeInTheDocument());
    expect(screen.queryByText(/OAuth2/i)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Email/i), { target: { value: "ranger@dwc.lk" } });
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: "RangerField!2026" } });
    fireEvent.click(screen.getByRole("button", { name: /^Sign in$/i }));

    // Map view + Gateway Offline Buffer warning banner (FR-BUF-03) + no Admin tab for Ranger
    await waitFor(() => expect(screen.getByText(/GW-01 · 7 queued/i)).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /^Admin$/i })).not.toBeInTheDocument();
    expect(screen.getByText(/elephas_maximus/i)).toBeInTheDocument();

    // Switch to High-Contrast Sunlight theme
    fireEvent.change(screen.getByLabelText("Theme mode"), { target: { value: "sunlight" } });
    expect(document.documentElement.dataset.theme).toBe("sunlight");

    // 1-tap alert acknowledge
    fireEvent.click(screen.getByRole("button", { name: /^Detections$/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Acknowledge" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
    await waitFor(() => expect(ackCalled).toBe(true));

    // Gallery lazy load & label correction
    fireEvent.click(screen.getByRole("button", { name: /^Gallery$/i }));
    await waitFor(() => expect(screen.getByText("elephas_maximus")).toBeInTheDocument());
    fireEvent.click(screen.getByAltText("CAM-01 elephas_maximus"));
    await waitFor(() => expect(screen.getByLabelText("Image Inspection Modal")).toBeInTheDocument());
    fireEvent.change(screen.getByPlaceholderText("Corrected species label"), { target: { value: "leopard" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/i }));
    await waitFor(() => expect(labelCorrected).toBe(true));

    // Retrieval planner mark done
    fireEvent.click(screen.getByRole("button", { name: /^Retrievals$/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /^Mark Retrieved$/i })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /^Mark Retrieved$/i }));
    await waitFor(() => expect(retrievalCompleted).toBe(true));

    // Analytics charts render cleanly
    fireEvent.click(screen.getByRole("button", { name: /^Analytics$/i }));
    await waitFor(() => expect(screen.getAllByTestId("chart-line")).toHaveLength(3));
    expect(screen.getByTestId("chart-bar")).toBeInTheDocument();

    // Commands panel dispatches downlink command
    fireEvent.click(screen.getByRole("button", { name: /^Commands$/i }));
    await waitFor(() => expect(screen.getByRole("heading", { name: /^Send Command$/i })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /^Send Command$/i }));
  });

  it("renders Admin tab for SUPER_ADMIN and executes policy updates", async () => {
    let policySaved = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const method = init?.method ?? "GET";
        if (url.endsWith("/api/v1/auth/refresh")) {
          return jsonResp({
            access_token: "jwt-admin",
            token_type: "bearer",
            expires_in: 900,
            refresh_token: "rt-adm",
            user: { id: "u-a1", email: "admin@dwc.lk", name: "Chief Admin", role: "SUPER_ADMIN", is_active: true },
          });
        }
        if (url.endsWith("/api/v1/auth/stream-ticket")) return jsonResp({ ticket: "st-2", expires_in: 30 });
        if (url.endsWith("/api/v1/nodes")) return jsonResp([]);
        if (url.endsWith("/api/v1/gateways/status")) return jsonResp([]);
        if (url.startsWith("/api/v1/alerts")) return jsonResp([]);
        if (url.endsWith("/api/v1/users")) return jsonResp([]);
        if (url.endsWith("/api/v1/admin/config")) {
          if (method === "PUT") policySaved = true;
          return jsonResp({
            heartbeat_cadence_sec: 900,
            low_battery_pct: 25,
            critical_battery_pct: 15,
            high_storage_pct: 85,
            gateway_stale_sec: 120,
            warm_cache_max_mb: 256,
            warm_cache_ttl_days: 180,
            archive_after_days: 365,
          });
        }
        if (url.endsWith("/api/v1/admin/health")) {
          return jsonResp({
            gateways: [],
            storage: {
              warm_cache: { items: 2, total_bytes: 2048 },
              originals_bucket: { name: "neth-originals", items: 2, total_bytes: 10240 },
              archive_bucket: { name: "neth-archive", items: 0, total_bytes: 0 },
              total_images: 2,
            },
            counts: { nodes: 0, unacknowledged_alerts: 0, quarantined_messages: 0 },
          });
        }
        if (url.endsWith("/api/v1/admin/quarantine")) return jsonResp([]);
        return jsonResp({});
      })
    );

    render(<App />);
    await waitFor(() => expect(screen.getByRole("button", { name: /^Admin$/i })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /^Admin$/i }));
    await waitFor(() => expect(screen.getByRole("heading", { name: /^Users$/i })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /Save Policy/i }));
    await waitFor(() => expect(policySaved).toBe(true));
  });

  it("deduplicates concurrent tryRefresh calls into a single network request", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResp({
        access_token: "jwt-deduped",
        token_type: "bearer",
        expires_in: 900,
        refresh_token: "rt-deduped",
        user: { id: "u-1", email: "ranger@dwc.lk", name: "Field Ranger", role: "RANGER", is_active: true },
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    const [r1, r2] = await Promise.all([apiClient.tryRefresh(), apiClient.tryRefresh()]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(r1?.access_token).toBe("jwt-deduped");
    expect(r2?.access_token).toBe("jwt-deduped");
  });
});
