import React, { useEffect, useState } from "react";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { useTheme } from "../context/ThemeContext";
import type { AuthProviders } from "../types/api";
import { BrandMark } from "./BrandMark";

const THEME_LABELS: Record<string, string> = {
  dark: "Dark",
  light: "Light",
  sunlight: "Sunlight",
};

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
      setError(err instanceof Error ? err.message : "Invalid email or password");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-canvas">
      <div className="auth-topbar">
        <button
          type="button"
          className="btn"
          aria-label="Cycle theme"
          style={{
            minHeight: 28,
            padding: "0.2rem 0.6rem",
            fontSize: "0.72rem",
            color: "var(--muted)",
            fontFamily: "var(--font-mono)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
          }}
          onClick={cycleTheme}
        >
          {THEME_LABELS[theme] ?? theme}
        </button>
      </div>

      <div className="auth-frame">
        <div className="auth-corners" aria-hidden="true" />

        <header style={{ display: "flex", alignItems: "center", gap: "0.75rem" }}>
          <BrandMark size={16} />
          <div>
            <h1
              style={{
                margin: 0,
                fontSize: "0.95rem",
                fontWeight: 600,
                letterSpacing: "0.14em",
                textTransform: "uppercase",
                lineHeight: 1.2,
              }}
            >
              NETH
            </h1>
            <p
              style={{
                margin: "0.2rem 0 0",
                color: "var(--muted)",
                fontSize: "0.78rem",
                letterSpacing: "0.01em",
              }}
            >
              Ecological Telemetry
            </p>
          </div>
        </header>

        <div className="auth-rule" />

        <form onSubmit={handleSubmit} style={{ display: "grid", gap: "1rem" }}>
          <label style={{ display: "grid", gap: "0.35rem" }}>
            <span className="hud-label">Email</span>
            <input
              className="input"
              type="email"
              required
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="operator@dwc.lk"
            />
          </label>
          <label style={{ display: "grid", gap: "0.35rem" }}>
            <span className="hud-label">Password</span>
            <input
              className="input"
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="••••••••••"
            />
          </label>

          {error && (
            <div role="alert" className="auth-error">
              {error}
            </div>
          )}

          <button
            type="submit"
            className="btn btn-primary"
            style={{ width: "100%", minHeight: 38, marginTop: "0.2rem" }}
            disabled={submitting}
          >
            {submitting ? "Signing in…" : "Sign in"}
          </button>
        </form>

        {providers.oidc_enabled && (
          <>
            <div className="auth-divider">OR</div>
            <a
              href="/api/v1/auth/oidc/authorize"
              className="btn"
              style={{ width: "100%", minHeight: 36, textDecoration: "none" }}
            >
              Continue with {providers.oidc_provider_name}
            </a>
          </>
        )}
      </div>

      <footer className="auth-footer">DWC · FIELD TELEMETRY</footer>
    </div>
  );
};
