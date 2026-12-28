import React from "react";

export const BrandMark: React.FC<{ size?: number }> = ({ size = 16 }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 16 16"
    fill="none"
    aria-hidden="true"
    style={{ display: "block", flexShrink: 0 }}
  >
    <rect x="2" y="2" width="12" height="12" stroke="var(--border-strong)" strokeWidth="1" />
    <path
      d="M8 1V4M8 12V15M1 8H4M12 8H15"
      stroke="var(--accent)"
      strokeWidth="1.25"
    />
    <circle cx="8" cy="8" r="1.5" fill="var(--accent)" />
  </svg>
);
