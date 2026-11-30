# NETH — Networked Ecological Telemetry Hub

Wildlife camera-trap telemetry, edge-AI detection, and field retrieval operations platform for the Department of Wildlife Conservation (DWC). Built by Group 22, Department of Computer Engineering, University of Peradeniya.

---

## Quick Start (One Command)

Run the entire containerized stack (dashboard, API, simulated LoRa gateway, mTLS MQTT broker, PostgreSQL, Redis, MinIO, and automated PKI + backups) from the repository root:

```bash
docker compose up --build -d
```

- **Dashboard**: `https://localhost:8443` *(accept the self-signed local certificate generated on first boot)*
- **Default dev login**: `admin@dwc.lk` / `SuperAdmin!2026`
- **Stop stack**: `docker compose down` *(add `-v` to wipe volumes)*

> **Production deployments:** copy [deploy/.env.example](deploy/.env.example) to `deploy/.env`, replace all `CHANGE_ME_*` secrets, and run:
> ```bash
> docker compose --env-file deploy/.env up --build -d
> ```

---

## Services Overview

| Service | Role | Port / Network |
|---|---|---|
| `dashboard` | React 18 UI behind Nginx HTTPS (`TLSv1.2+`) with SSE pass-through | `8443` (`edge_net`) |
| `backend` | FastAPI REST + SSE hub, auth/RBAC, ingestion, tiered storage | `8000` (`edge_net`, `iot_dmz`, `backend_net`) |
| `gateway` | LoRa RX / fleet simulator, SQLite WAL offline buffer, SD media watcher | `8080` (`iot_dmz`) |
| `mosquitto` | Eclipse Mosquitto mTLS broker with certificate-identity ACLs | `8883` (`iot_dmz`) |
| `postgres` | Primary relational database (`PostgreSQL 17`) | `5432` (`backend_net`) |
| `postgres-backup` | Daily `pg_dump` + SHA-256 checksum backup sidecar (14-day retention) | `backend_net` |
| `redis` | Warm image/thumbnail cache (`180`-day TTL + `PERSIST` pinning) | `6379` (`backend_net`) |
| `minio` | S3-compatible object storage for originals & cold archive | `9000` (`backend_net`) |
| `cert-init` | One-shot internal Root CA & mTLS/HTTPS certificate generator | — |

---

## How It Works

NETH separates continuous low-bandwidth field telemetry from physical high-resolution media retrieval:

- **Path A — Wireless Telemetry (`LoRa Mesh → Gateway → MQTT mTLS → FastAPI → SSE`):**
  Camera nodes transmit compact `< 60`-byte binary frames (`TELEMETRY_HEARTBEAT` and `DETECTION_EVENT`) signed with HKDF-SHA256 + 4-byte truncated HMAC-SHA256 MICs. The gateway adds radio metrics (`RSSI`/`SNR`/`SF`), buffers losslessly in SQLite WAL during outages, and relays over mTLS to the backend, which updates live alerts, retrieval scores, and the SSE dashboard in `< 1 s`.
- **Path B — Physical Media Retrieval (`SD / USB-C → Gateway Station → Tiered Storage`):**
  Rangers follow the Retrieval Planner ranking to swap SD cards and bulk-upload photos. Images pass Pillow pixel-bomb protection, SHA-256 deduplication, EXIF/context joining, and WebP thumbnail generation, then flow through Redis warm cache and indefinite MinIO/S3 object storage.

---

## Repository Structure

```text
packages/neth_proto/   < 60 B binary LoRa codec & HKDF/HMAC-SHA256 crypto
gateway/               LoRa transport/simulator, SQLite WAL buffer, MQTT bridge, SD watcher
backend/               FastAPI API, RBAC/OIDC auth, ingestion, retrieval planner, tiered storage
dashboard/             React 18 + TypeScript UI (Leaflet map, Chart.js analytics, sunlight mode)
deploy/                Dockerfiles, Nginx, Mosquitto mTLS config, PKI & backup scripts
tests/                 Unit, integration, adversarial security, and end-to-end tests
```

---

## Local Development & Tests

**Python packages & test suite**
```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
.\.venv\Scripts\pytest.exe -v
```

**React dashboard**
```powershell
cd dashboard
npm install
npm test -- --run
npm run build
```

---

## Technical Reference

<details>
<summary><strong>&lt; 60-Byte Binary LoRa Wire Format (<code>packages/neth_proto</code>)</strong></summary>

| Offset | Size | Field | Description |
|---|---|---|---|
| `0` | 1B | `magic` | `0x4E` (`'N'`) |
| `1` | 1B | `type_and_flags` | Top 3 bits = `PacketType` (`1..4`), low 5 bits = flags (`TEMP`, `HUM`, `PRESS`, `TELEM`, `RELAYED`) |
| `2` | 1B | `hops` | Mesh relay hop count (`0..15`) |
| `3` | 8B | `node_id` | Null-padded ASCII `^[A-Za-z0-9_-]{1,8}$` |
| `11` | 2B | `seq` | Big-endian `uint16` anti-replay sequence counter |
| `13` | 4B | `rtc` | Big-endian `uint32` device RTC Unix epoch timestamp |
| `17` | var | `body` | Payload (`TELEMETRY_HEARTBEAT`: 12..18B, `DETECTION_EVENT`: 4..33B, `DOWNLINK_CMD`: 2..18B, `CMD_ACK`: 3B) |
| `end-4` | 4B | `mic` | Truncated `HMAC-SHA256(HKDF(fleet_secret, node_id), frame[:-4])[:4]` |

Total frame lengths: `25..54` bytes (strictly `< 60` bytes, `FR-NOD-06`).

</details>

<details>
<summary><strong>SRS Requirement Traceability Matrix</strong></summary>

| SRS ID | Requirement Summary | Implementation | Verification Tests |
|---|---|---|---|
| `FR-NOD-01..07` | `<60B` binary contract, HB/Det types, optional/partial BME280 | `packages/neth_proto/src/neth_proto/codec.py`, `constants.py` | `tests/unit/test_proto_codec.py`, `tests/security/test_proto_adversarial.py` |
| `FR-GW-01..06` | Multi-hop RX, TLS MQTT pub, SD/USB station, downlink relay, radio metrics | `gateway/src/neth_gateway/{hal,mqtt_bridge,media_ingest,service}.py` | `tests/unit/test_gateway_buffer.py`, `tests/integration/test_gateway_service.py` |
| `FR-ING-01..06` | Broker ingest, quarantine ledger, 100-node scale, offline after `3x` cadence | `backend/src/neth_backend/services/{ingestion,mqtt_worker}.py` | `tests/integration/test_ingestion_pipeline.py`, `tests/security/test_ingestion_adversarial.py` |
| `FR-IMG-01..07` | Bulk upload, EXIF/ranger confirmation, context join, SHA-256 dedupe, WebP thumb, logged label override | `backend/src/neth_backend/services/images.py`, `api/images.py`, `dashboard/src/components/UploadModal.tsx` | `tests/integration/test_images_tiering.py`, `tests/security/test_images_adversarial.py` |
| `FR-STO-01..06` | Indefinite retention, Redis warm cache, S3/MinIO bucket, age/size eviction, starred items/categories, cold archive | `backend/src/neth_backend/storage/{object_store,warm_cache,tiering}.py` | `tests/unit/test_s3_sigv4.py`, `tests/integration/test_images_tiering.py` |
| `FR-API-01..03` | Versioned `/api/v1` REST API over TLS | `backend/src/neth_backend/api/router.py`, `deploy/nginx/nginx.conf` | All `tests/integration/*`, `tests/security/test_full_audit.py` |
| `FR-AUT-01..04` | Password + OIDC SSO, JWT rotation, Argon2id, server-enforced RBAC | `backend/src/neth_backend/security/{passwords,jwt,oidc,rbac}.py`, `api/{auth,users}.py` | `tests/unit/test_security.py`, `tests/integration/test_auth_users.py`, `tests/security/test_auth_adversarial.py` |
| `FR-MAP-01..04` | Leaflet OSM map, battery/status colors, inspector, `<1s` SSE updates | `dashboard/src/components/LiveMapView.tsx`, `realtime/hub.py`, `api/stream.py` | `tests/integration/test_ingestion_pipeline.py`, `dashboard/src/__tests__/dashboard.test.tsx` |
| `FR-DET-01..04` | Live detection feed, health alerts, Ranger acknowledgement + audit log | `backend/src/neth_backend/api/{detections,alerts}.py`, `dashboard/src/components/DetectionsAlertsView.tsx` | `tests/integration/test_ingestion_pipeline.py`, `dashboard/src/__tests__/dashboard.test.tsx` |
| `FR-GAL-01..04` | Lazy-paged gallery, filters, starring, label correction | `backend/src/neth_backend/api/images.py`, `dashboard/src/components/GalleryView.tsx` | `tests/integration/test_images_tiering.py`, `dashboard/src/__tests__/dashboard.test.tsx` |
| `FR-ANL-01..04` | Chart.js per-node trends & species frequency aggregation | `backend/src/neth_backend/api/analytics.py`, `dashboard/src/components/AnalyticsView.tsx` | `tests/integration/test_ingestion_pipeline.py`, `dashboard/src/__tests__/dashboard.test.tsx` |
| `FR-RET-01..05` | Priority score, ETA until full, live recompute, Ranger reset | `backend/src/neth_backend/services/planner.py`, `api/planner.py`, `dashboard/src/components/RetrievalPlannerView.tsx` | `tests/unit/test_planner_commands.py`, `tests/system/test_e2e_platform.py` |
| `FR-ADM-01..03` | User management, storage/alert policy config, gateway/storage health | `backend/src/neth_backend/api/{users,admin}.py`, `dashboard/src/components/AdminView.tsx` | `tests/integration/test_images_tiering.py`, `tests/security/test_full_audit.py` |
| `FR-CMD-01..04` | Extensible downlink commands, `pending`/`applied`/`failed` + hop ledger | `backend/src/neth_backend/services/commands.py`, `api/commands.py`, `dashboard/src/components/CommandsPanel.tsx` | `tests/unit/test_planner_commands.py`, `tests/system/test_e2e_platform.py` |
| `FR-BUF-01..03` | Disk WAL buffering, lossless FIFO replay preserving `rtc`, visible depth banner | `gateway/src/neth_gateway/buffer.py`, `mqtt_bridge.py`, `dashboard/src/components/Layout.tsx` | `tests/unit/test_gateway_buffer.py`, `tests/system/test_e2e_platform.py` |
| `NFR-PERF-01..02` | `<3s` warm view load (`<200ms` verified), 100-node sustained ingestion | Async SQLAlchemy + Redis warm cache + indexed queries | `tests/integration/test_ingestion_pipeline.py`, `tests/security/test_full_audit.py` |
| `NFR-SCAL-01` | Stateless horizontal scaling for backend & broker | Externalized state (PostgreSQL, Redis, MinIO, Mosquitto) | `deploy/docker-compose.yml` |
| `NFR-REL-01..02` | Outage buffering + automated daily `pg_dump` backups | `gateway/src/neth_gateway/buffer.py`, `deploy/scripts/backup_postgres.sh` | `tests/integration/test_gateway_service.py`, `tests/integration/test_docker_config.py` |
| `NFR-SEC-01..03` | mTLS Mosquitto, HTTPS Nginx, JWT/OIDC RBAC, per-node HKDF/MIC, DMZ network isolation | `packages/neth_proto/crypto.py`, `backend/security/*`, `deploy/{mosquitto,nginx,docker-compose.yml}` | `tests/security/*`, `tests/integration/test_docker_config.py` |
| `NFR-MNT-01`, `NFR-USE-01`, `NFR-PRT-01` | Decoupled externalized services, `<=3`-tap tablet UI + sunlight mode, multi-stage non-root containers | `dashboard/src/styles/theme.css`, `deploy/Dockerfile.*` | `dashboard/src/__tests__/dashboard.test.tsx`, `tests/integration/test_docker_config.py` |

</details>
