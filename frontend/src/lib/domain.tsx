import type { CSSProperties } from "react";

// Process codes (O2C, P2P, R2R…) get a stable colour, the same one everywhere
// (src/components/agent-ui.tsx in the Next.js app; see design.md §2.3).
const PROCESS_COLOURS = ["#00338D", "#0091DA", "#00A3A1", "#483698", "#6D2077", "#005EB8", "#00843D", "#E05206", "#1E49E2", "#470A68"];

export function processColour(code: string | null): string {
  if (!code) return "#7f8fa9";
  let h = 0;
  for (const ch of code) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PROCESS_COLOURS[h % PROCESS_COLOURS.length]!;
}

export const pc = (code: string | null) => ({ "--pc": processColour(code) }) as CSSProperties;

type DomainParts = { domain: string | null; industry: string | null; process: string | null; process_name: string | null };

/** Industry and process code as tags; a free-text domain as written. */
export function DomainTags({ a }: { a: DomainParts }) {
  if (!a.industry && !a.process) {
    return a.domain ? (
      <span className="al-tag" title={a.domain}>
        {a.domain}
      </span>
    ) : (
      <span className="dim">—</span>
    );
  }
  return (
    <span className="al-tags">
      {a.industry && (
        <span className="al-tag" title={a.industry}>
          {a.industry}
        </span>
      )}
      {a.process && (
        <span className="al-tag al-proc" style={pc(a.process)} title={a.process_name ? `${a.process} — ${a.process_name}` : a.process}>
          {a.process}
        </span>
      )}
    </span>
  );
}
