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
