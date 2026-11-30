import type {
  AdminHealth,
  AlertItem,
  AuthProviders,
  BulkUploadResponse,
  CommandItem,
  CommandSpec,
  DetectionItem,
  GalleryResponse,
  GatewayStatusItem,
  NodeSummary,
  PolicyConfig,
  QuarantineItem,
  RetrievalPlanItem,
  Role,
  StarredCategoryItem,
  TokenResponse,
  TrendsResponse,
  UserSummary,
} from "../types/api";

class NethApiClient {
  private accessToken: string | null = null;
  private onUnauthorized?: () => void;
  private refreshInFlight: Promise<TokenResponse | null> | null = null;

  setAccessToken(token: string | null): void {
    this.accessToken = token;
  }

  getAccessToken(): string | null {
    return this.accessToken;
  }

  setUnauthorizedHandler(handler: () => void): void {
    this.onUnauthorized = handler;
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    retryOn401 = true
  ): Promise<T> {
    const headers = new Headers(init.headers);
    if (this.accessToken) {
      headers.set("Authorization", `Bearer ${this.accessToken}`);
    }
    if (
      init.body &&
      !(init.body instanceof FormData) &&
      !(init.body instanceof URLSearchParams) &&
      !headers.has("Content-Type")
    ) {
      headers.set("Content-Type", "application/json");
    }

    const resp = await fetch(path, {
      ...init,
      headers,
      credentials: "include",
    });

    if (resp.status === 401 && retryOn401 && !path.includes("/auth/refresh")) {
      const refreshed = await this.tryRefresh();
      if (refreshed) {
        return this.request<T>(path, init, false);
      }
      this.onUnauthorized?.();
    }

    if (!resp.ok) {
      let msg = `HTTP ${resp.status}`;
      try {
        const err = await resp.json();
        if (err?.detail) msg = String(err.detail);
      } catch {
        // ignore non-json error body
      }
      throw new Error(msg);
    }

    if (resp.status === 204) {
      return undefined as T;
    }
    return (await resp.json()) as T;
  }

  async getAuthProviders(): Promise<AuthProviders> {
    return this.request<AuthProviders>("/api/v1/auth/providers", {}, false);
  }

  async login(email: string, password: string): Promise<TokenResponse> {
    const body = new URLSearchParams({ username: email, password });
    const data = await this.request<TokenResponse>(
      "/api/v1/auth/token",
      {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body,
      },
      false
    );
    this.accessToken = data.access_token;
    return data;
  }

  async tryRefresh(): Promise<TokenResponse | null> {
    if (this.refreshInFlight) {
      return this.refreshInFlight;
    }
    this.refreshInFlight = (async () => {
      try {
        const resp = await fetch("/api/v1/auth/refresh", {
          method: "POST",
          credentials: "include",
        });
        if (!resp.ok) return null;
        const data = (await resp.json()) as TokenResponse;
        this.accessToken = data.access_token;
        return data;
      } catch {
        return null;
      } finally {
        this.refreshInFlight = null;
      }
    })();
    return this.refreshInFlight;
  }

  async logout(): Promise<void> {
    try {
      await fetch("/api/v1/auth/logout", {
        method: "POST",
        credentials: "include",
      });
    } finally {
      this.accessToken = null;
    }
  }

  async getStreamTicket(): Promise<string> {
    const res = await this.request<{ ticket: string }>("/api/v1/auth/stream-ticket", {
      method: "POST",
    });
    return res.ticket;
  }

  async listNodes(): Promise<NodeSummary[]> {
    return this.request<NodeSummary[]>("/api/v1/nodes");
  }

  async listGateways(): Promise<GatewayStatusItem[]> {
    return this.request<GatewayStatusItem[]>("/api/v1/gateways/status");
  }

  async listDetections(params?: {
    node_id?: string;
    species?: string;
    limit?: number;
  }): Promise<DetectionItem[]> {
    const qs = new URLSearchParams();
    if (params?.node_id) qs.set("node_id", params.node_id);
    if (params?.species) qs.set("species", params.species);
    if (params?.limit) qs.set("limit", String(params.limit));
    const q = qs.toString();
    return this.request<DetectionItem[]>(`/api/v1/detections${q ? `?${q}` : ""}`);
  }

  async listAlerts(acknowledged?: boolean): Promise<AlertItem[]> {
    const qs = new URLSearchParams();
    if (acknowledged !== undefined) qs.set("acknowledged", String(acknowledged));
    const q = qs.toString();
    return this.request<AlertItem[]>(`/api/v1/alerts${q ? `?${q}` : ""}`);
  }

  async acknowledgeAlert(alertId: number): Promise<void> {
    await this.request(`/api/v1/alerts/${alertId}/acknowledge`, { method: "POST" });
  }

  async listImages(params: {
    node_id?: string;
    species?: string;
    lat?: string;
    lng?: string;
    radius_km?: string;
    start_date?: string;
    end_date?: string;
    starred?: boolean;
    limit?: number;
    offset?: number;
  }): Promise<GalleryResponse> {
    const qs = new URLSearchParams();
    if (params.node_id) qs.set("node_id", params.node_id);
    if (params.species) qs.set("species", params.species);
    if (params.lat && params.lng && params.radius_km) {
      qs.set("lat", params.lat);
      qs.set("lng", params.lng);
      qs.set("radius_km", params.radius_km);
    }
    if (params.start_date) qs.set("start_date", new Date(params.start_date).toISOString());
    if (params.end_date) qs.set("end_date", new Date(params.end_date).toISOString());
    if (params.starred) qs.set("starred", "true");
    qs.set("limit", String(params.limit ?? 12));
    qs.set("offset", String(params.offset ?? 0));
    return this.request<GalleryResponse>(`/api/v1/images?${qs.toString()}`);
  }

  async fetchAuthorizedBlobUrl(path: string): Promise<string> {
    const headers = new Headers();
    if (this.accessToken) headers.set("Authorization", `Bearer ${this.accessToken}`);
    const resp = await fetch(path, { headers, credentials: "include" });
    if (!resp.ok) throw new Error(`Failed loading image (${resp.status})`);
    const blob = await resp.blob();
    return URL.createObjectURL(blob);
  }

  async uploadImagesBulk(form: FormData): Promise<BulkUploadResponse> {
    return this.request<BulkUploadResponse>("/api/v1/images/bulk", {
      method: "POST",
      body: form,
    });
  }

  async toggleStarImage(imageId: string, starred: boolean): Promise<void> {
    await this.request(`/api/v1/images/${imageId}/star`, {
      method: "POST",
      body: JSON.stringify({ starred }),
    });
  }

  async listStarredCategories(): Promise<StarredCategoryItem[]> {
    return this.request<StarredCategoryItem[]>("/api/v1/images/starred-categories");
  }

  async starCategory(label: string): Promise<void> {
    await this.request("/api/v1/images/starred-categories", {
      method: "POST",
      body: JSON.stringify({ label }),
    });
  }

  async unstarCategory(label: string): Promise<void> {
    await this.request(`/api/v1/images/starred-categories/${encodeURIComponent(label)}`, {
      method: "DELETE",
    });
  }

  async correctClassification(
    imageId: string,
    label: string,
    reason?: string
  ): Promise<{ label: string; source: "human"; edge_label: string | null }> {
    return this.request(`/api/v1/images/${imageId}/classification`, {
      method: "PATCH",
      body: JSON.stringify({ label, reason }),
    });
  }

  async getTrends(params: {
    nodeIds?: string[];
    startDate?: string;
    endDate?: string;
  }): Promise<TrendsResponse> {
    const qs = new URLSearchParams();
    if (params.nodeIds && params.nodeIds.length > 0) {
      qs.set("node_ids", params.nodeIds.join(","));
    }
    if (params.startDate) qs.set("start_date", new Date(params.startDate).toISOString());
    if (params.endDate) qs.set("end_date", new Date(params.endDate).toISOString());
    return this.request<TrendsResponse>(`/api/v1/analytics/trends?${qs.toString()}`);
  }

  async getRetrievalPlan(): Promise<RetrievalPlanItem[]> {
    return this.request<RetrievalPlanItem[]>("/api/v1/planner/retrievals");
  }

  async completeRetrieval(nodeId: string, notes?: string): Promise<void> {
    await this.request(`/api/v1/planner/retrievals/${encodeURIComponent(nodeId)}/complete`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    });
  }

  async listSupportedCommands(): Promise<CommandSpec[]> {
    return this.request<CommandSpec[]>("/api/v1/commands/supported");
  }

  async listCommands(): Promise<CommandItem[]> {
    return this.request<CommandItem[]>("/api/v1/commands");
  }

  async sendCommand(payload: {
    node_id: string;
    type: string;
    params: Record<string, unknown>;
    gateway_id?: string;
  }): Promise<CommandItem> {
    return this.request<CommandItem>("/api/v1/commands", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  // Super Admin endpoints
  async listUsers(): Promise<UserSummary[]> {
    return this.request<UserSummary[]>("/api/v1/users");
  }

  async createUser(payload: {
    email: string;
    name: string;
    password: string;
    role: Role;
  }): Promise<UserSummary> {
    return this.request<UserSummary>("/api/v1/users", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async updateUser(
    userId: string,
    payload: { role?: Role; is_active?: boolean; name?: string }
  ): Promise<UserSummary> {
    return this.request<UserSummary>(`/api/v1/users/${userId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  async getAdminConfig(): Promise<PolicyConfig> {
    return this.request<PolicyConfig>("/api/v1/admin/config");
  }

  async updateAdminConfig(payload: Partial<PolicyConfig>): Promise<PolicyConfig> {
    return this.request<PolicyConfig>("/api/v1/admin/config", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  }

  async getAdminHealth(): Promise<AdminHealth> {
    return this.request<AdminHealth>("/api/v1/admin/health");
  }

  async runEviction(): Promise<{ evicted_age: number; evicted_capacity: number }> {
    return this.request("/api/v1/admin/storage/evict", { method: "POST" });
  }

  async runArchive(olderThanDays?: number): Promise<{ archived_count: number }> {
    return this.request("/api/v1/admin/storage/archive", {
      method: "POST",
      body: JSON.stringify(
        olderThanDays !== undefined ? { older_than_days: olderThanDays } : {}
      ),
    });
  }

  async listQuarantine(): Promise<QuarantineItem[]> {
    return this.request<QuarantineItem[]>("/api/v1/admin/quarantine");
  }
}

export const apiClient = new NethApiClient();
