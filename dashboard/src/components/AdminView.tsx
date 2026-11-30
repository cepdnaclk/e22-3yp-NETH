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
    <div style={{ display: "grid", gap: "0.75rem" }}>
      {statusMsg && <div className="badge badge-ok">{statusMsg}</div>}

      <div className="grid-2">
        <section className="card" style={{ alignContent: "start" }}>
          <h2 className="section-title" style={{ marginBottom: "0.75rem" }}>Users</h2>
          <form onSubmit={handleCreateUser} style={{ display: "grid", gap: "0.45rem", marginBottom: "0.9rem" }}>
            <input
              className="input"
              type="email"
              placeholder="Email"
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
              placeholder="Password (min 10 chars)"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              required
            />
            <div style={{ display: "flex", gap: "0.45rem" }}>
              <select
                className="select"
                value={newRole}
                onChange={(e) => setNewRole(e.target.value as Role)}
              >
                <option value="RANGER">Ranger</option>
                <option value="SUPER_ADMIN">Admin</option>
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
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id}>
                  <td>{u.email}</td>
                  <td>{u.role === "SUPER_ADMIN" ? "Admin" : "Ranger"}</td>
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

        <section className="card" style={{ alignContent: "start" }}>
          <h2 className="section-title" style={{ marginBottom: "0.75rem" }}>Policies</h2>
          {config && (
            <form onSubmit={handleSaveConfig} style={{ display: "grid", gap: "0.55rem" }}>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
                <span style={{ fontSize: "0.84rem" }}>Warm Cache Max (MB)</span>
                <input
                  className="input mono"
                  type="number"
                  value={config.warm_cache_max_mb}
                  onChange={(e) =>
                    setConfig({ ...config, warm_cache_max_mb: Number(e.target.value) })
                  }
                />
              </label>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
                <span style={{ fontSize: "0.84rem" }}>Warm Cache TTL (days)</span>
                <input
                  className="input mono"
                  type="number"
                  value={config.warm_cache_ttl_days}
                  onChange={(e) =>
                    setConfig({ ...config, warm_cache_ttl_days: Number(e.target.value) })
                  }
                />
              </label>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
                <span style={{ fontSize: "0.84rem" }}>Archive After (days)</span>
                <input
                  className="input mono"
                  type="number"
                  value={config.archive_after_days}
                  onChange={(e) =>
                    setConfig({ ...config, archive_after_days: Number(e.target.value) })
                  }
                />
              </label>
              <label style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
                <span style={{ fontSize: "0.84rem" }}>Heartbeat Cadence (sec)</span>
                <input
                  className="input mono"
                  type="number"
                  value={config.heartbeat_cadence_sec}
                  onChange={(e) =>
                    setConfig({ ...config, heartbeat_cadence_sec: Number(e.target.value) })
                  }
                />
              </label>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "0.45rem", marginTop: "0.35rem" }}>
                <button type="submit" className="btn btn-primary">
                  Save Policy
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() =>
                    void apiClient.runEviction().then((r) => {
                      setStatusMsg(
                        `Evicted ${r.evicted_age} expired, ${r.evicted_capacity} over limit`
                      );
                      return loadAll();
                    })
                  }
                >
                  Evict Cache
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
                  Archive Cold Storage
                </button>
              </div>
            </form>
          )}
        </section>
      </div>

      <div className="grid-2">
        <section className="card" style={{ alignContent: "start" }}>
          <h2 className="section-title" style={{ marginBottom: "0.75rem" }}>System Health</h2>
          {health && (
            <div style={{ display: "grid", gap: "0.65rem" }}>
              <div className="telemetry-grid-3">
                <div className="telemetry-cell">
                  <div className="hud-label">Warm Cache</div>
                  <div className="mono" style={{ fontWeight: 600, marginTop: "0.2rem" }}>
                    {health.storage.warm_cache.items} items
                  </div>
                  <div className="mono" style={{ fontSize: "0.75rem", color: "var(--muted)" }}>
                    {(health.storage.warm_cache.total_bytes / 1024).toFixed(1)} KB
                  </div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">Originals</div>
                  <div className="mono" style={{ fontWeight: 600, marginTop: "0.2rem" }}>
                    {health.storage.originals_bucket.items} objects
                  </div>
                  <div className="mono" style={{ fontSize: "0.75rem", color: "var(--muted)" }}>
                    {(health.storage.originals_bucket.total_bytes / 1024).toFixed(1)} KB
                  </div>
                </div>
                <div className="telemetry-cell">
                  <div className="hud-label">Archive</div>
                  <div className="mono" style={{ fontWeight: 600, marginTop: "0.2rem" }}>
                    {health.storage.archive_bucket.items} objects
                  </div>
                  <div className="mono" style={{ fontSize: "0.75rem", color: "var(--muted)" }}>
                    {(health.storage.archive_bucket.total_bytes / 1024).toFixed(1)} KB
                  </div>
                </div>
              </div>

              {health.gateways.map((g) => (
                <div key={g.gateway_id} className="telemetry-cell mono" style={{ fontSize: "0.78rem" }}>
                  <strong>{g.gateway_id}</strong> · Queue: {g.buffer_depth} · Lag: {g.broker_lag_ms} ms ·
                  SF{g.spreading_factor ?? "?"} · {g.band_mhz ?? "?"} MHz · RSSI {g.rssi_dbm ?? "?"} dBm ·
                  SNR {g.snr_db ?? "?"} dB
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="card" style={{ alignContent: "start" }}>
          <h2 className="section-title" style={{ marginBottom: "0.75rem" }}>
            Quarantine ({quarantine.length})
          </h2>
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
                  <td className="mono">{q.gateway_id}</td>
                  <td>{q.error_reason}</td>
                  <td className="mono" style={{ fontSize: "0.77rem", color: "var(--muted)" }}>
                    {new Date(q.received_at).toLocaleString()}
                  </td>
                </tr>
              ))}
              {quarantine.length === 0 && (
                <tr>
                  <td colSpan={3} style={{ color: "var(--muted)" }}>
                    No quarantined packets.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </section>
      </div>
    </div>
  );
};
