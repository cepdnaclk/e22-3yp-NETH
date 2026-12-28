import React, { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type { ImageItem, StarredCategoryItem } from "../types/api";
import { UploadModal } from "./UploadModal";

const AuthorizedImage: React.FC<{
  src: string;
  alt: string;
  style?: React.CSSProperties;
}> = ({ src, alt, style }) => {
  const [blobUrl, setBlobUrl] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let created: string | null = null;
    void apiClient
      .fetchAuthorizedBlobUrl(src)
      .then((u) => {
        created = u;
        if (active) setBlobUrl(u);
      })
      .catch(() => {
        if (active) setBlobUrl(null);
      });
    return () => {
      active = false;
      if (created) URL.revokeObjectURL(created);
    };
  }, [src]);

  if (!blobUrl) {
    return (
      <div
        style={{
          ...style,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          background: "var(--surface-alt)",
          color: "var(--muted)",
          fontSize: "0.8rem",
        }}
      >
        Loading...
      </div>
    );
  }
  return <img src={blobUrl} alt={alt} style={style} />;
};

export const GalleryView: React.FC<{ initialNodeId?: string }> = ({ initialNodeId }) => {
  const [items, setItems] = useState<ImageItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const limit = 12;

  const [nodeFilter, setNodeFilter] = useState(initialNodeId ?? "");
  const [speciesFilter, setSpeciesFilter] = useState("");
  const [latFilter, setLatFilter] = useState("");
  const [lngFilter, setLngFilter] = useState("");
  const [radiusKm, setRadiusKm] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [starredOnly, setStarredOnly] = useState(false);

  const [starredCats, setStarredCats] = useState<StarredCategoryItem[]>([]);
  const [newStarCat, setNewStarCat] = useState("");
  const [selected, setSelected] = useState<ImageItem | null>(null);
  const [overrideLabel, setOverrideLabel] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [showUpload, setShowUpload] = useState(false);

  useEffect(() => {
    if (initialNodeId !== undefined) {
      setOffset(0);
      setNodeFilter(initialNodeId);
    }
  }, [initialNodeId]);

  const loadGallery = useCallback(async () => {
    const [res, cats] = await Promise.all([
      apiClient.listImages({
        node_id: nodeFilter || undefined,
        species: speciesFilter || undefined,
        lat: latFilter || undefined,
        lng: lngFilter || undefined,
        radius_km: radiusKm || undefined,
        start_date: startDate || undefined,
        end_date: endDate || undefined,
        starred: starredOnly || undefined,
        limit,
        offset,
      }),
      apiClient.listStarredCategories(),
    ]);
    setItems(res.items);
    setTotal(res.total);
    setStarredCats(cats);
  }, [
    nodeFilter,
    speciesFilter,
    latFilter,
    lngFilter,
    radiusKm,
    startDate,
    endDate,
    starredOnly,
    offset,
  ]);

  useEffect(() => {
    void loadGallery();
  }, [loadGallery]);

  const toggleStar = async (img: ImageItem) => {
    await apiClient.toggleStarImage(img.id, !img.starred);
    await loadGallery();
    if (selected?.id === img.id) {
      setSelected({ ...img, starred: !img.starred });
    }
  };

  const handleStarCategory = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newStarCat.trim()) return;
    await apiClient.starCategory(newStarCat.trim());
    setNewStarCat("");
    await loadGallery();
  };

  const handleCorrection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selected || !overrideLabel.trim()) return;
    await apiClient.correctClassification(selected.id, overrideLabel.trim(), overrideReason.trim());
    setOverrideLabel("");
    setOverrideReason("");
    await loadGallery();
    setSelected(null);
  };

  return (
    <div style={{ display: "grid", gap: "0.75rem" }}>
      <section className="card" style={{ display: "grid", gap: "0.65rem" }}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
          <h2 className="section-title">Gallery</h2>
          <button type="button" className="btn btn-primary" onClick={() => setShowUpload(true)}>
            Upload Photos
          </button>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: "0.45rem" }}>
          <input
            className="input"
            placeholder="Node ID"
            value={nodeFilter}
            onChange={(e) => { setOffset(0); setNodeFilter(e.target.value); }}
          />
          <input
            className="input"
            placeholder="Species"
            value={speciesFilter}
            onChange={(e) => { setOffset(0); setSpeciesFilter(e.target.value); }}
          />
          <input
            className="input"
            style={{ width: 98 }}
            placeholder="Lat"
            value={latFilter}
            onChange={(e) => { setOffset(0); setLatFilter(e.target.value); }}
          />
          <input
            className="input"
            style={{ width: 98 }}
            placeholder="Lng"
            value={lngFilter}
            onChange={(e) => { setOffset(0); setLngFilter(e.target.value); }}
          />
          <input
            className="input"
            style={{ width: 98 }}
            placeholder="Radius km"
            value={radiusKm}
            onChange={(e) => { setOffset(0); setRadiusKm(e.target.value); }}
          />
          <input
            className="input"
            type="date"
            aria-label="Start date"
            value={startDate}
            onChange={(e) => { setOffset(0); setStartDate(e.target.value); }}
          />
          <input
            className="input"
            type="date"
            aria-label="End date"
            value={endDate}
            onChange={(e) => { setOffset(0); setEndDate(e.target.value); }}
          />
          <label style={{ display: "flex", alignItems: "center", gap: "0.35rem", fontSize: "0.82rem" }}>
            <input
              type="checkbox"
              checked={starredOnly}
              onChange={(e) => { setOffset(0); setStarredOnly(e.target.checked); }}
            />
            Starred only
          </label>
        </div>

        <form onSubmit={handleStarCategory} style={{ display: "flex", flexWrap: "wrap", gap: "0.45rem", alignItems: "center" }}>
          <span style={{ fontSize: "0.8rem", color: "var(--muted)" }}>Pinned species:</span>
          {starredCats.map((c) => (
            <button
              key={c.label}
              type="button"
              className="btn"
              onClick={() => void apiClient.unstarCategory(c.label).then(loadGallery)}
              title="Unpin species"
            >
              ★ {c.label} ×
            </button>
          ))}
          <input
            className="input"
            placeholder="Pin species..."
            value={newStarCat}
            onChange={(e) => setNewStarCat(e.target.value)}
          />
          <button type="submit" className="btn">
            Pin
          </button>
        </form>
      </section>

      <div className="grid-3">
        {items.map((img) => (
          <article key={img.id} className="card" style={{ display: "grid", gap: "0.45rem" }}>
            <div
              style={{ cursor: "pointer", background: "var(--bg)", borderRadius: 3, overflow: "hidden" }}
              onClick={() => { setSelected(img); setOverrideLabel(img.classification?.label ?? ""); }}
            >
              <AuthorizedImage
                src={img.thumbnail_url}
                alt={`${img.node_id} ${img.classification?.label ?? "capture"}`}
                style={{ width: "100%", height: 180, objectFit: "cover", display: "block" }}
              />
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.4rem" }}>
              <div style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
                <strong>{img.classification?.label ?? "Unclassified"}</strong>
                <span className="badge badge-info">{img.tier}</span>
              </div>
              <button
                type="button"
                className="btn"
                style={{ minHeight: 26, padding: "0.15rem 0.5rem" }}
                aria-label={img.starred ? "Unstar image" : "Star image"}
                onClick={() => void toggleStar(img)}
              >
                {img.starred ? "★ Starred" : "☆ Star"}
              </button>
            </div>
            <div className="mono" style={{ fontSize: "0.76rem", color: "var(--muted)" }}>
              {img.node_id} · {new Date(img.captured_at).toLocaleString()}
            </div>
            <div className="mono" style={{ fontSize: "0.76rem", color: "var(--muted)" }}>
              {((img.classification?.confidence ?? 0) * 100).toFixed(0)}% conf
              {img.context.temp_c !== null ? ` · ${img.context.temp_c}°C` : ""}
              {img.context.battery_pct !== null ? ` · ${img.context.battery_pct}% bat` : ""}
            </div>
          </article>
        ))}
        {items.length === 0 && (
          <div className="card" style={{ color: "var(--muted)" }}>
            No images match current filters.
          </div>
        )}
      </div>

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span className="mono" style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
          Showing {items.length} of {total} photos
        </span>
        <div style={{ display: "flex", gap: "0.45rem" }}>
          <button
            type="button"
            className="btn"
            disabled={offset === 0}
            onClick={() => setOffset((o) => Math.max(0, o - limit))}
          >
            Previous
          </button>
          <button
            type="button"
            className="btn"
            disabled={offset + limit >= total}
            onClick={() => setOffset((o) => o + limit)}
          >
            Next
          </button>
        </div>
      </div>

      {selected && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Image Inspection Modal">
          <div className="modal-card" style={{ display: "grid", gap: "0.75rem" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h3 className="section-title">
                <span className="mono">{selected.node_id}</span> · {selected.classification?.label ?? "Unclassified"}
              </h3>
              <button type="button" className="btn" onClick={() => setSelected(null)}>
                Close
              </button>
            </div>

            <AuthorizedImage
              src={selected.original_url}
              alt={`Full resolution ${selected.id}`}
              style={{ width: "100%", maxHeight: 420, objectFit: "contain", borderRadius: 3, background: "var(--bg)" }}
            />

            <div className="telemetry-cell mono" style={{ fontSize: "0.8rem", display: "grid", gap: "0.2rem" }}>
              <div>Captured: {new Date(selected.captured_at).toLocaleString()}</div>
              <div>
                Edge model: {selected.classification?.edge_label ?? "none"} (
                {((selected.classification?.edge_confidence ?? 0) * 100).toFixed(1)}%) · Source:{" "}
                {selected.classification?.source ?? "edge"}
              </div>
              <div>
                Telemetry: {selected.context.battery_pct ?? "—"}% bat ·{" "}
                {selected.context.temp_c ?? "—"}°C · {selected.context.humidity_pct ?? "—"}% RH ·{" "}
                {selected.context.lat?.toFixed(4) ?? "—"}, {selected.context.lng?.toFixed(4) ?? "—"}
              </div>
            </div>

            <form onSubmit={handleCorrection} style={{ display: "grid", gap: "0.5rem" }}>
              <strong style={{ fontSize: "0.85rem" }}>Override classification</strong>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "0.45rem" }}>
                <input
                  className="input"
                  placeholder="Corrected species label"
                  value={overrideLabel}
                  onChange={(e) => setOverrideLabel(e.target.value)}
                  required
                />
                <input
                  className="input"
                  placeholder="Reason (optional)"
                  value={overrideReason}
                  onChange={(e) => setOverrideReason(e.target.value)}
                />
                <button type="submit" className="btn btn-primary">
                  Save
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {showUpload && (
        <UploadModal onClose={() => setShowUpload(false)} onUploaded={loadGallery} />
      )}
    </div>
  );
};
