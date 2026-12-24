import { useMemo } from "react";
import { offsetText } from "@/lib/time";

/** Every zone to choose from, by part of the world, each with what it is ahead of UTC today. */
export function ZoneSelect({ zones, value, onChange, disabled, id }: {
  zones: string[];
  value: string;
  onChange: (tz: string) => void;
  disabled?: boolean;
  id?: string;
}) {
  const groups = useMemo(() => {
    const by = new Map<string, { tz: string; label: string }[]>();
    // The one in use stays on the list, whatever it is: the choice never changes by itself.
    for (const tz of zones.includes(value) ? zones : [value, ...zones]) {
      const [area, ...place] = tz.split("/");
      const name = (place.length ? place.join(" / ") : tz).replace(/_/g, " ");
      const offset = offsetText(tz);
      const key = place.length ? area! : "Everywhere";
      if (!by.has(key)) by.set(key, []);
      by.get(key)!.push({ tz, label: offset === name ? name : `${name} (${offset})` });
    }
    return [...by];
  }, [zones, value]);
  return (
    <select id={id} className="input" aria-label="Time zone" value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
      {groups.map(([area, places]) => (
        <optgroup key={area} label={area}>
          {places.map((p) => (
            <option key={p.tz} value={p.tz}>
              {p.label}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}
