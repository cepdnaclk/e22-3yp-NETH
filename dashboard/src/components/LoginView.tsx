import React, { useEffect, useState } from "react";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { useTheme } from "../context/ThemeContext";
import type { AuthProviders } from "../types/api";

export const LoginView: React.FC = () => {
  const { login } = useAuth();
  const { theme, cycleTheme } = useTheme();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [providers, setProviders] = useState<AuthProviders>({
    password: true,
    oidc_enabled: false,
    oidc_provider_name: "Google",
  });

  useEffect(() => {
    void apiClient.getAuthProviders().then(setProviders).catch(() => undefined);
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await login(email.trim(), password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="app-shell" style={{ justifyContent: "center", alignItems: "center", padding: "1.5rem" }}>
      <div className="card" style={{ maxWidth: 440, width: "100%" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "1rem" }}>
          <div>
            <h1 style={{ margin: 0, fontSize: "1.35rem" }}>NETH Telemetry Hub</h1>
            <p style={{ margin: "0.25rem 0 0", color: "var(--muted)", fontSize: "0.9rem" }}>
              Department of Wildlife Conservation · Group 22
            </p>
          </div>
          <button type="button" className="btn" onClick={cycleTheme}>
            Theme: {theme}
          </button>
        </div>

        <form onSubmit={handleSubmit} style={{ display: "grid", gap: "0.85rem" }}>
          <label style={{ display: "grid", gap: "0.25rem" }}>
            <span>Email</span>
            <input
              className="input"
              type="email"
              required
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="ranger@dwc.lk"
            />
          </label>
          <label style={{ display: "grid", gap: "0.25rem" }}>
            <span>Password</span>
            <input
              className="input"
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          {error && (
            <div role="alert" className="badge badge-danger" style={{ borderRadius: 6, padding: "0.5rem" }}>
              {error}
            </div>
          )}
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? "Signing in..." : "Sign in with OAuth2"}
          </button>
        </form>

        {providers.oidc_enabled && (
          <div style={{ marginTop: "1rem", borderTop: "1px solid var(--border)", paddingTop: "1rem" }}>
            <a
              href="/api/v1/auth/oidc/authorize"
              className="btn"
              style={{ display: "block", textAlign: "center", textDecoration: "none" }}
            >
              Sign in with {providers.oidc_provider_name} (OIDC SSO)
            </a>
          </div>
        )}
      </div>
    </div>
  );
};
