import React, { useState } from "react";
import { apiClient } from "../api/client";
import type { BulkUploadResponse } from "../types/api";

interface UploadModalProps {
  onClose: () => void;
  onUploaded: () => Promise<void>;
}

export const UploadModal: React.FC<UploadModalProps> = ({ onClose, onUploaded }) => {
  const [files, setFiles] = useState<File[]>([]);
  const [defaultNodeId, setDefaultNodeId] = useState("");
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [result, setResult] = useState<BulkUploadResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (files.length === 0) return;
    setUploading(true);
    setError(null);
    try {
      const form = new FormData();
      if (defaultNodeId.trim()) form.append("default_node_id", defaultNodeId.trim());
      if (Object.keys(overrides).length > 0) {
        form.append("captured_at_overrides", JSON.stringify(overrides));
      }
      for (const f of files) {
        form.append("files", f);
      }
      const res = await apiClient.uploadImagesBulk(form);
      setResult(res);
      if (res.ingested > 0) {
        await onUploaded();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  };

  const needsConfirm = result?.results.filter((r) => r.status === "needs_confirmation") ?? [];

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Upload Retrieved Photos">
      <div className="modal-card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <h2 className="section-title">Upload Photos</h2>
          <button type="button" className="btn" onClick={onClose}>
            Close
          </button>
        </div>

        <form onSubmit={handleUpload} style={{ display: "grid", gap: "0.75rem", marginTop: "1rem" }}>
          <label style={{ display: "grid", gap: "0.3rem" }}>
            <span style={{ fontSize: "0.82rem", color: "var(--muted)" }}>
              Photos (JPEG, PNG, WEBP · max 15 MB)
            </span>
            <input
              type="file"
              multiple
              accept="image/jpeg,image/png,image/webp"
              onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
            />
          </label>
          <label style={{ display: "grid", gap: "0.3rem" }}>
            <span style={{ fontSize: "0.82rem", color: "var(--muted)" }}>
              Default Node ID
            </span>
            <input
              className="input"
              value={defaultNodeId}
              onChange={(e) => setDefaultNodeId(e.target.value)}
              placeholder="CAM-01"
            />
          </label>

          {needsConfirm.length > 0 && (
            <div className="telemetry-cell" style={{ display: "grid", gap: "0.5rem" }}>
              <strong style={{ fontSize: "0.85rem" }}>Confirm Capture Time</strong>
              <p style={{ margin: 0, fontSize: "0.8rem", color: "var(--muted)" }}>
                Enter the node ID above and confirm capture time for files missing EXIF metadata:
              </p>
              {needsConfirm.map((item) => (
                <div key={item.filename} style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
                  <span className="mono" style={{ flex: 1, fontSize: "0.8rem" }}>{item.filename}</span>
                  <input
                    className="input"
                    type="datetime-local"
                    onChange={(e) => {
                      if (e.target.value) {
                        setOverrides((prev) => ({
                          ...prev,
                          [item.filename]: new Date(e.target.value).toISOString(),
                        }));
                      }
                    }}
                  />
                </div>
              ))}
            </div>
          )}

          {error && <div className="badge badge-danger">{error}</div>}
          {result && (
            <div className="badge badge-info mono">
              Ingested: {result.ingested} · Duplicates: {result.duplicates} · Needs confirmation:{" "}
              {result.needs_confirmation} · Rejected: {result.rejected}
            </div>
          )}

          <button type="submit" className="btn btn-primary" disabled={uploading || files.length === 0}>
            {uploading ? "Uploading..." : "Upload"}
          </button>
        </form>
      </div>
    </div>
  );
};
