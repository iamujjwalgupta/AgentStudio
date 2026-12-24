import { createContext, useContext } from "react";
import { ago, elapsed, formatFull, formatTime, HERE, type TimeStyle, zoneText } from "@/lib/time";

/** The zone times are shown in: the workspace's, set once signed in (app/RequireAuth.tsx). */
const TimeZone = createContext(HERE);
export const TimeZoneProvider = TimeZone.Provider;
export const useTimeZone = () => useContext(TimeZone);

/**
 * A time, in the workspace's zone. Pointing at it says the whole of it and names the zone. `as`
 * is how it reads: one of the styles of lib/time.ts, "ago" ("5 min ago") or "elapsed" ("5 min").
 */
export function Time({ at, as = "short", none = "—" }: { at: string | null | undefined; as?: TimeStyle | "ago" | "elapsed"; none?: string }) {
  const tz = useTimeZone();
  const full = formatFull(at, tz);
  if (!at || !full) return <>{none}</>;
  return (
    <time dateTime={at} title={full}>
      {as === "ago" ? ago(at, tz) : as === "elapsed" ? elapsed(at) : formatTime(at, tz, as)}
    </time>
  );
}

/** "Asia/Kolkata (UTC+05:30)": the zone, by its offset at `at`. */
export function ZoneName({ at }: { at?: string }) {
  return <>{zoneText(useTimeZone(), at ? new Date(at) : new Date())}</>;
}

/** "Times in Asia/Kolkata (UTC+05:30)", beside a list of them. */
export function ZoneNote({ className = "zone-note" }: { className?: string }) {
  return <span className={className}>Times in {zoneText(useTimeZone())}</span>;
}
