# NETH — Networked Ecological Telemetry Hub

Software implementation of the **NETH (Networked Ecological Telemetry Hub)** Software Requirements Specification (Group 22, Department of Computer Engineering, University of Peradeniya) for the Department of Wildlife Conservation (DWC).

## Architecture Overview

NETH separates wireless telemetry from physical image retrieval across two complementary data paths:

1. **Path A (Continuous & Wireless — LoRa Mesh -> Gateway -> MQTT TLS -> FastAPI -> SSE Dashboard)**
   - Camera nodes (`ESP32-S3 + Edge AI`) transmit compact `< 60`-byte binary packets over multi-hop LoRa (`TELEMETRY_HEARTBEAT` & `DETECTION_EVENT`) authenticated with HKDF-SHA256 derived keys and 4-byte truncated HMAC-SHA256 MICs (`neth_proto`).
   - Gateway (`neth_gateway`) receives packets over UART/SLIP (`SerialLoRaTransport`) or the multi-hop `SimulatedMeshTransport`, enforces anti-replay windows, attaches RSSI/SNR/SF/band radio metrics, buffers to durable SQLite WAL storage during internet outages, and replays FIFO over MQTT TLS 1.2+.
   - Backend (`neth_backend`) ingests uplink packets, quarantines malformed/tampered records, raises deduplicated health & detection alerts, updates the storage-aware Retrieval Planner, and pushes live events to the dashboard over SSE in `< 1s`.

2. **Path B (Asynchronous & Physical — SD / USB-C -> Gateway Media Watcher -> Tiered Storage)**
   - Rangers follow the Retrieval Planner ranking to swap SD cards and ingest photos via the Gateway local station or USB-C/SD watcher.
   - Images undergo Pillow pixel-bomb protection (`MAX_IMAGE_PIXELS = 25M`), SHA-256 deduplication, EXIF/filename metadata parsing with Ranger confirmation fallback, WebP thumbnail generation, and temporal context joining against stored `Telemetry` & `Detection` records.
   - Tiered storage (`TieredStorageManager`) caches recent and starred images/thumbnails in Redis warm cache (`180`-day TTL, `PERSIST` pinning on starred items & species categories), keeps all originals indefinitely in S3/MinIO, evicts unstarred cache entries by age/capacity, and supports Super Admin cold archival.

---

## `< 60`-Byte Binary LoRa Wire Format (`packages/neth_proto`)

| Offset | Size | Field | Description |
|---|---|---|---|
| `0` | 1B | `magic` | `0x4E` (`'N'`) |
| `1` | 1B | `type_and_flags` | Top 3 bits = `PacketType` (`1..4`), low 5 bits = flags (`TEMP`, `HUM`, `PRESS`, `TELEM`, `RELAYED`) |
| `2` | 1B | `hops` | Mesh relay hop count (`0..15`) |
| `3` | 8B | `node_id` | Null-padded ASCII `^[A-Za-z0-9_-]{1,8}$` |
| `11` | 2B | `seq` | Big-endian `uint16` anti-replay sequence counter |
| `13` | 4B | `rtc` | Big-endian `uint32` device RTC Unix epoch timestamp |
| `17` | var | `body` | Packet-type specific payload (`TELEMETRY_HEARTBEAT`: 12..18B, `DETECTION_EVENT`: 4..33B, `DOWNLINK_CMD`: 2..18B, `CMD_ACK`: 3B) |
| `end-4` | 4B | `mic` | Truncated `HMAC-SHA256(HKDF(fleet_secret, node_id), frame[:-4])[:4]` |

- **Total frame lengths**: `25..54` bytes (strictly `< 60` bytes by design, `FR-NOD-06`).

---

## Local Development & Verification

### Python Packages & Tests
```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
.\.venv\Scripts\pytest.exe -v
```

### React 18 TypeScript Dashboard
```powershell
cd dashboard
npm install
npm test -- --run
npm run build
```

### Containerized Production Stack (Docker)
```powershell
Copy-Item deploy\.env.example deploy\.env
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up --build -d
```
Access the HTTPS dashboard at `https://localhost:8443` (self-signed local Root CA generated into `deploy/certs/ca.crt`).

---

## SRS Requirement Traceability Matrix

| SRS ID | Requirement Summary | Implementation | Verification Tests |
|---|---|---|---|
| `FR-NOD-01..07` | `<60B` binary contract, HB/Det types, optional/partial BME280 | `packages/neth_proto/src/neth_proto/codec.py`, `constants.py` | `tests/unit/test_proto_codec.py`, `tests/security/test_proto_adversarial.py` |
| `FR-GW-01..06` | Multi-hop RX, TLS MQTT pub, SD/USB station, downlink relay, radio metrics | `gateway/src/neth_gateway/{hal,mqtt_bridge,media_ingest,service}.py` | `tests/unit/test_gateway_buffer.py`, `tests/integration/test_gateway_service.py` |
| `FR-ING-01..06` | Broker ingest, quarantine ledger, 100-node scale, offline after `3x` cadence | `backend/src/neth_backend/services/{ingestion,mqtt_worker}.py` | `tests/integration/test_ingestion_pipeline.py`, `tests/security/test_ingestion_adversarial.py` |
| `FR-IMG-01..07` | Bulk upload, EXIF/ranger confirmation, context join, SHA-256 dedupe, WebP thumb, logged label override | `backend/src/neth_backend/services/images.py`, `api/images.py`, `dashboard/src/components/UploadModal.tsx` | `tests/integration/test_images_tiering.py`, `tests/security/test_images_adversarial.py` |
| `FR-STO-01..06` | Indefinite retention, Redis warm cache, S3/MinIO bucket, age/size eviction, starred items/categories, cold archive | `backend/src/neth_backend/storage/{object_store,warm_cache,tiering}.py` | `tests/unit/test_s3_sigv4.py`, `tests/integration/test_images_tiering.py` |
| `FR-API-01..03` | Versioned `/api/v1` REST API over TLS | `backend/src/neth_backend/api/router.py`, `deploy/nginx/nginx.conf` | All `tests/integration/*`, `tests/security/test_full_audit.py` |
| `FR-AUT-01..04` | OAuth2 + OIDC SSO, JWT rotation, Argon2id, server-enforced RBAC | `backend/src/neth_backend/security/{passwords,jwt,oidc,rbac}.py`, `api/{auth,users}.py` | `tests/unit/test_security.py`, `tests/integration/test_auth_users.py`, `tests/security/test_auth_adversarial.py` |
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
| `NFR-SEC-01..03` | mTLS Mosquitto, HTTPS Nginx, OAuth2/OIDC RBAC, per-node HKDF/MIC, DMZ network isolation | `packages/neth_proto/crypto.py`, `backend/security/*`, `deploy/{mosquitto,nginx,docker-compose.yml}` | `tests/security/*`, `tests/integration/test_docker_config.py` |
| `NFR-MNT-01`, `NFR-USE-01`, `NFR-PRT-01` | Decoupled externalized services, `<=3`-tap tablet UI + sunlight mode, multi-stage non-root containers | `dashboard/src/styles/theme.css`, `deploy/Dockerfile.*` | `dashboard/src/__tests__/dashboard.test.tsx`, `tests/integration/test_docker_config.py` |
