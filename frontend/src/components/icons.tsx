import type { ReactNode } from "react";

// Small line icons on the 16-unit grid of the Next.js app's agent-ui.tsx.
const Svg = ({ children, size = 15 }: { children: ReactNode; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    {children}
  </svg>
);
type P = { size?: number };

export const ChatIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M2.4 3.2h11.2v7.4H7.4L4.2 13.2v-2.6H2.4z" />
  </Svg>
);
export const ListIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M5.5 4h8M5.5 8h8M5.5 12h8" />
    <circle cx="2.7" cy="4" r=".6" fill="currentColor" />
    <circle cx="2.7" cy="8" r=".6" fill="currentColor" />
    <circle cx="2.7" cy="12" r=".6" fill="currentColor" />
  </Svg>
);
export const GridIcon = ({ size }: P) => (
  <Svg size={size}>
    <rect x="2.4" y="2.4" width="4.4" height="4.4" rx="1" />
    <rect x="9.2" y="2.4" width="4.4" height="4.4" rx="1" />
    <rect x="2.4" y="9.2" width="4.4" height="4.4" rx="1" />
    <rect x="9.2" y="9.2" width="4.4" height="4.4" rx="1" />
  </Svg>
);
export const LayersIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M8 2.2l6 3.2-6 3.2-6-3.2z" />
    <path d="M2 8.6l6 3.2 6-3.2" />
  </Svg>
);
export const OpenIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M9 2.5h4.5V7M13.5 2.5L7.5 8.5" />
    <path d="M12 9.5v3a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h3" />
  </Svg>
);
export const EyeIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8s-2.4 4.5-6.5 4.5S1.5 8 1.5 8z" />
    <circle cx="8" cy="8" r="1.9" />
  </Svg>
);
export const MoreIcon = ({ size }: P) => (
  <Svg size={size}>
    <circle cx="3.5" cy="8" r=".9" fill="currentColor" />
    <circle cx="8" cy="8" r=".9" fill="currentColor" />
    <circle cx="12.5" cy="8" r=".9" fill="currentColor" />
  </Svg>
);
export const ArchiveIcon = ({ size }: P) => (
  <Svg size={size}>
    <rect x="2.3" y="2.6" width="11.4" height="3.1" rx="0.8" />
    <path d="M3.4 5.7v6.6c0 .6.5 1.1 1.1 1.1h7c.6 0 1.1-.5 1.1-1.1V5.7" />
    <path d="M6.5 8.4h3" />
  </Svg>
);
export const RestoreIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M3 8a5 5 0 1 0 1.5-3.6" />
    <path d="M2.6 2.9v2.9h2.9" />
  </Svg>
);
export const RunIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M5.4 3.4l6.4 4.6-6.4 4.6z" />
  </Svg>
);
