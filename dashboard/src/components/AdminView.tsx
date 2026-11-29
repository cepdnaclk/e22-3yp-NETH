import React, { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type {
  AdminHealth,
  PolicyConfig,
  QuarantineItem,
  Role,
  UserSummary,
} from "../types/api";

export const AdminView: React.FC = () => {
  const [users, setUsers] = useState<UserSummary[]>([]);
  const [config, setConfig] = useState<PolicyConfig | null>(null);
  const [health, setHealth] = useState<AdminHealth | null>(null);
  const [quarantine, setQuarantine] = useState<QuarantineItem[]>([]);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newRole, setNewRole] = useState<Role>("RANGER");

  const loadAll = useCallback(async () => {
    const [u, c, h, q] = await Promise.all([
      apiClient.listUsers(),
      apiClient.getAdminConfig(),
      apiClient.getAdminHealth(),
      apiClient.listQuarantine(),
    ]);
    setUsers(u);
    setConfig(c);
    setHealth(h);
    setQuarantine(q);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    await apiClient.createUser({
      email: newEmail,
      name: newName,
      password: newPassword,
      role: newRole,
    });
    setNewEmail("");
    setNewName("");
    setNewPassword("");
    setStatusMsg("User created");
    await loadAll();
  };

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!config) return;
    setConfig(await apiClient.updateAdminConfig(config));
    setStatusMsg("Policies saved");
  };

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      {statusMsg && <div className="badge badge-ok">{statusMsg}</div>}

      <div className="grid-2">
        <section className="card">
          <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>User & Role Administration (FR-ADM-01)</h2>
          <form onSubmit={handleCreateUser} style={{ display: "grid", gap: "0.5rem", marginBottom: "1rem" }}>
            <input
              className="input"
              type="email"
              placeholder="User email"
              value={newEmail}
              onChange={(e) => setNewEmail(e.target.value)}
              required
            />
            <input
              className="input"
              placeholder="Full name"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              required
            />
            <input
              className="input"
              type="password"
              minLength={10}
              placeholder="Initial password (min 10 chars)"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              required
            />
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <select
                className="select"
                value={newRole}
                onChange={(e) => setNewRole(e.target.value as Role)}
              >
                <option value="RANGER">RANGER</option>
                <option value="SUPER_ADMIN">SUPER_ADMIN</option>
              </select>
              <button type="submit" className="btn btn-primary">
                Create User
              </button>
            </div>
          </form>

          <table className="table">
            <thead>
              <tr>
                <th>Email</th>
                <th>Role</th>
                <th>Status</th>
                <th>Toggle</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id}>
                  <td>{u.email}</td>
                  <td>{u.role}</td>
                  <td>{u.is_active ? "Active" : "Disabled"}</td>
                  <td>
                    <button
                      type="button"
                      className="btn"
                      onClick={() =>
                        void apiClient
                          .updateUser(u.id, { is_active: !u.is_active })
                          .then(loadAll)
                      }
                    >
                      {u.is_active ? "Disable" : "Enable"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="card">
          <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>Storage & Alert Policy (FR-ADM-02)</h2>
          {config && (
            <form onSubmit={handleSaveConfig} style={{ display: "grid", gap: "0.55rem" }}>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span>Warm Cache Max (MB)</span>
                <input
                  className="input"
                  type="number"
                  value={config.warm_cache_max_mb}
                  onChange={(e) =>
                    setConfig({ ...config, warm_cache_max_mb: Number(e.target.value) })
                  }
                />
              </label>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span>Warm Cache TTL (days)</span>
                <input
                  className="input"
                  type="number"
                  value={config.warm_cache_ttl_days}
                  onChange={(e) =>
                    setConfig({ ...config, warm_cache_ttl_days: Number(e.target.value) })
                  }
                />
              </label>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span>Archive After (days)</span>
                <input
                  className="input"
                  type="number"
                  value={config.archive_after_days}
                  onChange={(e) =>
                    setConfig({ ...config, archive_after_days: Number(e.target.value) })
                  }
                />
              </label>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span>Heartbeat Cadence (sec)</span>
                <input
                  className="input"
                  type="number"
                  value={config.heartbeat_cadence_sec}
                  onChange={(e) =>
                    setConfig({ ...config, heartbeat_cadence_sec: Number(e.target.value) })
                  }
                />
              </label>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", marginTop: "0.5rem" }}>
                <button type="submit" className="btn btn-primary">
                  Save Policy
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() =>
                    void apiClient.runEviction().then((r) => {
                      setStatusMsg(
                        `Evicted age=${r.evicted_age}, cap=${r.evicted_capacity}`
                      );
                      return loadAll();
                    })
                  }
                >
                  Run Cache Eviction
                </button>
                <button
                  type="button"
                  className="btn btn-danger"
                  onClick={() =>
                    void apiClient.runArchive().then((r) => {
                      setStatusMsg(`Archived ${r.archived_count} cold objects`);
                      return loadAll();
                    })
                  }
                >
                  Archive Cold Data
                </button>
              </div>
            </form>
          )}
        </section>
      </div>

      <div className="grid-2">
        <section className="card">
          <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>System & Storage Health (FR-ADM-03)</h2>
          {health && (
            <div style={{ display: "grid", gap: "0.5rem" }}>
              <div>
                Warm Cache: {health.storage.warm_cache.items} items (
                {(health.storage.warm_cache.total_bytes / 1024).toFixed(1)} KB)
              </div>
              <div>
                Originals Bucket ({health.storage.originals_bucket.name}):{" "}
                {health.storage.originals_bucket.items} objects (
                {(health.storage.originals_bucket.total_bytes / 1024).toFixed(1)} KB)
              </div>
              <div>
                Archive Bucket ({health.storage.archive_bucket.name}):{" "}
                {health.storage.archive_bucket.items} objects (
                {(health.storage.archive_bucket.total_bytes / 1024).toFixed(1)} KB)
              </div>
              {health.gateways.map((g) => (
                <div key={g.gateway_id} style={{ padding: "0.5rem", background: "var(--surface-alt)", borderRadius: 6 }}>
                  <strong>{g.gateway_id}</strong> · Buffer Depth: {g.buffer_depth} · Lag:{" "}
                  {g.broker_lag_ms}ms · SF{g.spreading_factor ?? "?"} {g.band_mhz ?? "?"} MHz ·
                  RSSI {g.rssi_dbm ?? "?"} dBm / SNR {g.snr_db ?? "?"} dB
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>Quarantined Messages ({quarantine.length})</h2>
          <table className="table">
            <thead>
              <tr>
                <th>Gateway</th>
                <th>Reason</th>
                <th>Time</th>
              </tr>
            </thead>
            <tbody>
              {quarantine.slice(0, 10).map((q) => (
                <tr key={q.id}>
                  <td>{q.gateway_id}</td>
                  <td>{q.error_reason}</td>
                  <td>{new Date(q.received_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>
    </div>
  );
};
