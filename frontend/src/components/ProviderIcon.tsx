/**
 * The AI providers' logos, from the Next.js app's ConnectorIcons (the five model
 * keys only, for now; Connections will bring the rest). Unknown kinds draw nothing.
 */
export function ProviderIcon({ kind, size = 22 }: { kind: string; size?: number }) {
  switch (kind) {
    case "anthropic":
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
          <rect width="24" height="24" rx="4" fill="#d97757" />
          <path d="M13.8 6.5h-3.6L6 17.5h2.8l1-2.7h4.4l1 2.7h2.8L13.8 6.5zm-3.2 6.3l1.4-3.8 1.4 3.8h-2.8z" fill="#ffffff" />
        </svg>
      );
    case "gemini":
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
          <rect width="24" height="24" rx="4" fill="#1b72e8" />
          <path d="M12 4c0 4.4-3.6 8-8 8 4.4 0 8 3.6 8 8 0-4.4 3.6-8 8-8-4.4 0-8-3.6-8-8z" fill="#ffffff" />
        </svg>
      );
    case "openai":
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
          <rect width="24" height="24" rx="4" fill="#0f0f0f" />
          <g fill="none" stroke="#ffffff" strokeWidth="1.6" strokeLinejoin="round">
            <path d="M12 5l6 3.5v7L12 19l-6-3.5v-7z" />
            <path d="M12 5v7l6 3.5M12 12l-6 3.5" />
          </g>
        </svg>
      );
    case "azure_openai":
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
          <rect width="24" height="24" rx="4" fill="#0078d4" />
          <path d="M10.6 5h3.1l-5 13.8H5.4L10.6 5zm3.9 4.6l4.1 9.2h-7.6l4.6-1.5-2.3-3.9 1.2-3.8z" fill="#ffffff" />
        </svg>
      );
    case "openai_compatible":
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
          <rect width="24" height="24" rx="4" fill="#475569" />
          <g fill="none" stroke="#ffffff" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 7.5L5 12l4 4.5M15 7.5l4 4.5-4 4.5" />
            <circle cx="12" cy="12" r="1.3" fill="#ffffff" stroke="none" />
          </g>
        </svg>
      );
    default:
      return null;
  }
}
