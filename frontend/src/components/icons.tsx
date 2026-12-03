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
export const ExportIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M8 2.5v7.5M5 7.5l3 3 3-3M2.5 12.5h11" />
  </Svg>
);
export const ShareIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M8 10.4V2.2" />
    <path d="M5.2 4.9L8 2.1l2.8 2.8" />
    <path d="M3.2 8.6v4.1c0 .65.5 1.2 1.15 1.2h7.3c.65 0 1.15-.55 1.15-1.2V8.6" />
  </Svg>
);
export const TrashIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M2.6 4.2h10.8" />
    <path d="M6.5 4.2V2.9c0-.45.35-.8.8-.8h1.4c.45 0 .8.35.8.8v1.3" />
    <path d="M12.1 4.2l-.45 8.5c-.03.75-.6 1.3-1.3 1.3H5.65c-.7 0-1.27-.55-1.3-1.3L3.9 4.2" />
    <path d="M6.65 6.9v4.2M9.35 6.9v4.2" />
  </Svg>
);
export const CrossIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M4.2 4.2l7.6 7.6M11.8 4.2l-7.6 7.6" />
  </Svg>
);
export const CopyIcon = ({ size }: P) => (
  <Svg size={size}>
    <rect x="5.4" y="5.4" width="8.4" height="8.4" rx="1.4" />
    <path d="M10.6 5.4V3.6c0-.8-.6-1.4-1.4-1.4H3.6c-.8 0-1.4.6-1.4 1.4v5.6c0 .8.6 1.4 1.4 1.4h1.8" />
  </Svg>
);
export const CheckIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M3.2 8.4l3 3 6.6-6.8" />
  </Svg>
);
export const AlertIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M8 2.2l6.2 11H1.8z" />
    <path d="M8 6.4v3M8 11.3v.1" />
  </Svg>
);
export const ShieldIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M8 1.8l5 1.9v3.9c0 3.1-2.1 5.6-5 6.6-2.9-1-5-3.5-5-6.6V3.7z" />
  </Svg>
);
export const BookIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M2.4 3.2c1.9-.8 3.8-.8 5.6.4 1.8-1.2 3.7-1.2 5.6-.4v9.6c-1.9-.8-3.8-.8-5.6.4-1.8-1.2-3.7-1.2-5.6-.4z" />
    <path d="M8 3.6v9.6" />
  </Svg>
);
export const ClockIcon = ({ size }: P) => (
  <Svg size={size}>
    <circle cx="8" cy="8" r="6" />
    <path d="M8 4.8V8l2.2 1.5" />
  </Svg>
);
export const SearchIcon = ({ size }: P) => (
  <Svg size={size}>
    <circle cx="7" cy="7" r="4.3" />
    <path d="M10.2 10.2l3.4 3.4" />
  </Svg>
);
export const ArrowRightIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M3 8h9.8M8.8 4l4 4-4 4" />
  </Svg>
);
export const DocIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M4 1.8h5.2L12.4 5v9.2H4z" />
    <path d="M9 1.8V5.2h3.4M6 8h4.4M6 10.6h4.4" />
  </Svg>
);
export const PlugIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M5.6 1.8v3M10.4 1.8v3M3.8 4.8h8.4v2.4a4.2 4.2 0 0 1-8.4 0zM8 11.4v2.8" />
  </Svg>
);
export const SparkIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M8 1.8l1.4 4.1 4.1 1.4-4.1 1.4L8 12.8l-1.4-4.1-4.1-1.4 4.1-1.4z" />
  </Svg>
);
export const WrenchIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M10.4 2.3a3.2 3.2 0 0 0-3.9 4.1L2.4 10.5a1.3 1.3 0 0 0 1.9 1.9l4.1-4.1a3.2 3.2 0 0 0 4.1-3.9l-2 2-1.8-.3-.3-1.8z" />
  </Svg>
);
export const PencilIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M10.6 2.8l2.6 2.6-7.6 7.6H3v-2.6z" />
    <path d="M9.2 4.2l2.6 2.6" />
  </Svg>
);
export const ArrowLeftIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M13 8H3.2M7.2 4L3.2 8l4 4" />
  </Svg>
);
export const ChevronIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M4.5 6.2L8 9.8l3.5-3.6" />
  </Svg>
);
export const UploadIcon = ({ size }: P) => (
  <Svg size={size}>
    <path d="M8 10.5V2.6M5 5.4l3-2.9 3 2.9M2.6 10.4v2.2c0 .6.5 1.1 1.1 1.1h8.6c.6 0 1.1-.5 1.1-1.1v-2.2" />
  </Svg>
);
