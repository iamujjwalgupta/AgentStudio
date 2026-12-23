/** Times on the platform's pages are in the reader's own time zone: they belong to no workspace. */
export const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

export const usd = (n: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 }).format(n);

/** An amount typed in dollars: a number, null when left empty (no limit), or undefined when it is neither. */
export function typedUsd(text: string): number | null | undefined {
  const t = text.replace(/[$,\s]/g, "");
  if (!t) return null;
  return /^\d+(\.\d{1,2})?$/.test(t) ? Number(t) : undefined;
}
