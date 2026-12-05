import { MATRICES } from "./index";

/**
 * Value Stream boxes as places an agent can work, keyed "<tower>:<code>", e.g.
 * "p2p:5.9.2". An agent's Brief lists its boxes (spec.profile.streamBoxes); the
 * Value Stream shows each box's agents and the Agents list filters on them.
 * Safe to import in the browser.
 */
export type StreamBox = {
  key: string;
  tower: string;
  /** "P2P", "O2C", "R2R". */
  matrix: string;
  /** The column the box sits in, keyed like a box ("p2p:5.9"). */
  columnKey: string;
  columnName: string;
  code: string;
  name: string;
  /** "P2P › 5.9.2 Validate, Approve, & Post Invoices / Credit Notes" */
  label: string;
};

export const STREAM_BOXES: StreamBox[] = Object.entries(MATRICES).flatMap(([tower, m]) =>
  m.columns.flatMap((col) =>
    col.items.map((it) => ({
      key: `${tower}:${it.code}`,
      tower,
      matrix: m.label,
      columnKey: `${tower}:${col.code}`,
      columnName: col.name,
      code: it.code,
      name: it.name,
      label: `${m.label} › ${it.code} ${it.name}`,
    })),
  ),
);

export type StreamColumn = { key: string; tower: string; matrix: string; code: string; name: string; label: string };
export const STREAM_COLUMNS: StreamColumn[] = Object.entries(MATRICES).flatMap(([tower, m]) =>
  m.columns.map((col) => ({
    key: `${tower}:${col.code}`,
    tower,
    matrix: m.label,
    code: col.code,
    name: col.name,
    label: `${m.label} › ${col.code} ${col.name}`,
  })),
);

const BY_KEY = new Map(STREAM_BOXES.map((b) => [b.key, b]));
export const streamBox = (key: string) => BY_KEY.get(key);
/** A box's label; an unknown key (a box since removed from the matrix) is shown as written. */
export const streamLabel = (key: string) => BY_KEY.get(key)?.label ?? key;

/** Whether a box key belongs to a column key ("p2p:5.9.2" is in "p2p:5.9", "p2p:5.10.1" is not). */
export const inColumn = (boxKey: string, columnKey: string) => boxKey === columnKey || boxKey.startsWith(`${columnKey}.`);
