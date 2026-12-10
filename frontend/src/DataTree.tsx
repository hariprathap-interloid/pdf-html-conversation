import { useState } from "react";

// Sample JSON as a tree. Clicking a node gives its path in the template path grammar
// (a.b[0].c, ["odd key"]). Arrays show their first item, so a list's fields can be picked.

const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/;
export const joinKey = (base: string, key: string) =>
  IDENT.test(key) ? (base ? `${base}.${key}` : key) : `${base}["${key.replace(/"/g, '\\"')}"]`;

function preview(v: unknown): string {
  if (v === null) return "null";
  if (Array.isArray(v)) return `[${v.length}]`;
  if (typeof v === "object") return "{…}";
  const s = String(v);
  return typeof v === "string" ? `"${s.length > 40 ? s.slice(0, 40) + "…" : s}"` : s;
}

function Node({ name, value, path, depth, onPick }: {
  name: string; value: unknown; path: string; depth: number; onPick: (p: string, v: unknown) => void;
}) {
  const [open, setOpen] = useState(depth < 1);
  const isObj = value !== null && typeof value === "object";
  const children: [string, unknown, string][] = !isObj ? [] : Array.isArray(value)
    ? value.slice(0, 1).map((v, i) => [`[${i}]`, v, `${path}[${i}]`])
    : Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, v, joinKey(path, k)]);
  return (
    <li>
      <div className="tree-row">
        {isObj ? <button className="twisty" onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}</button> : <span className="twisty" />}
        <button className="tree-key" title={`use ${path}`} onClick={() => onPick(path, value)} data-path={path}>{name}</button>
        <span className="tree-val">{preview(value)}</span>
      </div>
      {isObj && open && children.length > 0 && (
        <ul>{children.map(([k, v, p]) => <Node key={p} name={k} value={v} path={p} depth={depth + 1} onPick={onPick} />)}</ul>
      )}
    </li>
  );
}

export default function DataTree({ data, onPick }: { data: unknown; onPick: (path: string, value: unknown) => void }) {
  if (data === null || data === undefined) return <p className="muted">No sample data yet. Upload or paste JSON below.</p>;
  if (typeof data !== "object") return <p className="muted">The sample data is a single value.</p>;
  const entries: [string, unknown, string][] = Array.isArray(data)
    ? data.slice(0, 1).map((v, i) => [`[${i}]`, v, `[${i}]`])
    : Object.entries(data as Record<string, unknown>).map(([k, v]) => [k, v, joinKey("", k)]);
  return (
    <ul className="tree">
      {entries.map(([k, v, p]) => <Node key={p} name={k} value={v} path={p} depth={0} onPick={onPick} />)}
    </ul>
  );
}

/** "items[0].qty" relative to the list "items" -> "qty"; unrelated paths get "$." so they read from the root. */
export function relativeTo(list: string | undefined, path: string): string {
  if (!list) return path;
  const m = path.match(/^(.*?)\[\d+\](?:\.(.*))?$/);
  if (m && m[1] === list) return m[2] ?? ".";
  return path.startsWith("$.") ? path : `$.${path}`;
}
