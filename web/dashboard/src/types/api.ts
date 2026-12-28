export type Role = "SUPER_ADMIN" | "RANGER";

export interface UserSummary {
  id: string;
  email: string;
  name: string;
  role: Role;
  is_active: boolean;
  created_at?: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  refresh_token: string;
  user: UserSummary;
}

export interface AuthProviders {
  password: boolean;
  oidc_enabled: boolean;
  oidc_provider_name: string;
}

export interface NodeClimate {
  temp_c: number | null;
  humidity_pct: number | null;
  pressure_hpa: number | null;
  photo_count: number;
  hops: number;
  rssi_dbm: number | null;
  snr_db: number | null;
}

export interface NodeLatestDetection {
  id: number;
  label: string;
  confidence: number;
  ts: string;
  hops: number;
}

export interface NodeSummary {
  node_id: string;
  type: string;
  lat: number;
  lng: number;
  status: "online" | "offline" | "sleeping";
  battery_pct: number;
  storage_pct: number;
  last_heartbeat_at: string | null;
  heartbeat_cadence_sec: number | null;
  latest_climate: NodeClimate | null;
  latest_detection: NodeLatestDetection | null;
}

export interface GatewayStatusItem {
  gateway_id: string;
  last_seen_at: string;
  is_stale: boolean;
  buffer_depth: number;
  broker_lag_ms: number;
  rssi_dbm: number | null;
  snr_db: number | null;
  spreading_factor: number | null;
  band_mhz: number | null;
  rx_ok_count: number;
  rx_quarantine_count: number;
}

export interface DetectionItem {
  id: number;
  node_id: string;
  ts: string;
  gateway_received_at: string;
  ingested_at: string;
  label: string;
  confidence: number;
  hops: number;
  rssi_dbm: number | null;
  snr_db: number | null;
}

export interface AlertItem {
  id: number;
  node_id: string | null;
  gateway_id: string | null;
  type: string;
  severity: "info" | "warning" | "critical";
  message: string;
  created_at: string;
  ack_by: string | null;
  ack_by_email: string | null;
  ack_at: string | null;
}

export interface ImageItem {
  id: string;
  node_id: string;
  captured_at: string;
  ingested_at: string;
  checksum_sha256: string;
  mime_type: string;
  size_bytes: number;
  width: number;
  height: number;
  tier: "warm" | "bucket" | "archive";
  starred: boolean;
  thumbnail_url: string;
  original_url: string;
  context: {
    battery_pct: number | null;
    temp_c: number | null;
    humidity_pct: number | null;
    pressure_hpa: number | null;
    lat: number | null;
    lng: number | null;
  };
  classification: {
    label: string;
    confidence: number;
    source: "edge" | "human";
    edge_label: string | null;
    edge_confidence: number | null;
    corrected_by: string | null;
    corrected_at: string | null;
  } | null;
}

export interface GalleryResponse {
  total: number;
  limit: number;
  offset: number;
  items: ImageItem[];
}

export interface StarredCategoryItem {
  label: string;
  starred_by: string | null;
  created_at: string;
}

export interface BulkUploadResponse {
  total: number;
  ingested: number;
  duplicates: number;
  needs_confirmation: number;
  rejected: number;
  results: Array<{
    filename: string;
    status: "ingested" | "duplicate" | "needs_confirmation" | "rejected";
    image_id?: string;
    missing?: string[];
    reason?: string;
  }>;
}

export interface TrendsResponse {
  nodes: Array<{
    node_id: string;
    points: Array<{
      ts: string;
      battery_pct: number;
      storage_pct: number;
      temp_c: number | null;
      humidity_pct: number | null;
      pressure_hpa: number | null;
      photo_count: number;
    }>;
  }>;
  capture_frequency: Array<{
    bucket: string;
    photo_count: number;
    detection_count: number;
  }>;
  species_frequency: Array<{
    label: string;
    count: number;
    avg_confidence: number;
  }>;
}

export interface RetrievalPlanItem {
  node_id: string;
  priority_score: number;
  storage_pct: number;
  effective_storage_pct: number;
  capture_rate_per_hour: number;
  storage_growth_pct_per_hour: number;
  estimated_hours_until_full: number | null;
  battery_pct: number;
  lat: number;
  lng: number;
  status: string;
  last_heartbeat_at: string | null;
  retrieval_reset_at: string | null;
}

export interface CommandSpec {
  name: string;
  code: number;
  description: string;
}

export interface CommandItem {
  id: string;
  cmd_seq: number;
  node_id: string;
  gateway_id: string;
  type: string;
  params: Record<string, unknown>;
  status: "pending" | "applied" | "failed";
  hops: number | null;
  issued_by: string | null;
  sent_at: string;
  ack_at: string | null;
}

export interface PolicyConfig {
  heartbeat_cadence_sec: number;
  low_battery_pct: number;
  critical_battery_pct: number;
  high_storage_pct: number;
  gateway_stale_sec: number;
  warm_cache_max_mb: number;
  warm_cache_ttl_days: number;
  archive_after_days: number;
}

export interface AdminHealth {
  gateways: Array<{
    gateway_id: string;
    last_seen_at: string;
    buffer_depth: number;
    broker_lag_ms: number;
    rssi_dbm: number | null;
    snr_db: number | null;
    spreading_factor: number | null;
    band_mhz: number | null;
    rx_ok_count: number;
    rx_quarantine_count: number;
  }>;
  storage: {
    warm_cache: { items: number; total_bytes: number };
    originals_bucket: { name: string; items: number; total_bytes: number };
    archive_bucket: { name: string; items: number; total_bytes: number };
    total_images: number;
  };
  counts: {
    nodes: number;
    unacknowledged_alerts: number;
    quarantined_messages: number;
  };
}

export interface QuarantineItem {
  id: number;
  gateway_id: string;
  topic: string;
  raw_payload: string;
  error_reason: string;
  received_at: string;
}
