import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type { UserSummary } from "../types/api";

export interface LiveEvent {
  type: string;
  ts: string;
  data: Record<string, unknown>;
}

interface AuthContextValue {
  user: UserSummary | null;
  loading: boolean;
  streamConnected: boolean;
  lastEvent: LiveEvent | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<UserSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [streamConnected, setStreamConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState<LiveEvent | null>(null);

  useEffect(() => {
    apiClient.setUnauthorizedHandler(() => {
      apiClient.setAccessToken(null);
      setUser(null);
    });

    let active = true;
    (async () => {
      const refreshed = await apiClient.tryRefresh();
      if (active && refreshed) {
        setUser(refreshed.user);
      }
      if (active) setLoading(false);
    })();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!user) {
      setStreamConnected(false);
      return;
    }
    let closed = false;
    let source: EventSource | null = null;
    let timer: number | null = null;

    const connectSse = async () => {
      if (closed) return;
      try {
        const ticket = await apiClient.getStreamTicket();
        if (closed || typeof EventSource === "undefined") return;
        source = new EventSource(`/api/v1/stream/events?ticket=${encodeURIComponent(ticket)}`);
        source.addEventListener("connected", () => setStreamConnected(true));
        for (const evName of [
          "telemetry",
          "detection",
          "alert",
          "alert_ack",
          "node_status",
          "gateway_status",
          "planner_update",
          "command_update",
        ]) {
          source.addEventListener(evName, (msg) => {
            try {
              const parsed = JSON.parse((msg as MessageEvent).data) as LiveEvent;
              setLastEvent(parsed);
            } catch {
              // ignore parse failure
            }
          });
        }
        source.onerror = () => {
          setStreamConnected(false);
          source?.close();
          source = null;
          if (!closed) {
            timer = window.setTimeout(connectSse, 3000);
          }
        };
      } catch {
        setStreamConnected(false);
        if (!closed) {
          timer = window.setTimeout(connectSse, 5000);
        }
      }
    };

    void connectSse();
    return () => {
      closed = true;
      if (timer !== null) window.clearTimeout(timer);
      source?.close();
    };
  }, [user]);

  const login = useCallback(async (email: string, password: string) => {
    const res = await apiClient.login(email, password);
    setUser(res.user);
  }, []);

  const logout = useCallback(async () => {
    await apiClient.logout();
    setUser(null);
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, streamConnected, lastEvent, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
};

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
