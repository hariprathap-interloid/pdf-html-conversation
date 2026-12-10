import { useRef, useState } from "react";
import type { BBox, Block, PageInfo } from "./types";

// The original page as an image, with one SVG rectangle per block. The SVG viewBox is the page in pt,
// the same space as block.bbox, so no coordinate maths is needed beyond the pointer conversion.

export const KIND_COLOR: Record<string, string> = {
  text: "#3b82f6", field: "#16a34a", image: "#d946ef", crop: "#64748b", chart: "#f97316",
  table: "#0891b2", cards: "#a855f7", box: "#94a3b8", rule: "#94a3b8",
};

type Drag =
  | { mode: "move"; id: string; start: [number, number]; orig: BBox }
  | { mode: "resize"; id: string; corner: "tl" | "br"; start: [number, number]; orig: BBox }
  | { mode: "draw"; start: [number, number]; now: [number, number] };

interface Props {
  page: PageInfo;
  imageUrl: string;
  blocks: Block[];
  selected: string | null;
  tool: "select" | "draw";
  showKinds: Set<string>;
  onSelect: (id: string | null) => void;
  onChange: (id: string, bbox: BBox, final: boolean) => void;
  onDraw: (bbox: BBox) => void;
}

const area = (b: BBox) => (b[2] - b[0]) * (b[3] - b[1]);
const r1 = (v: number) => Math.round(v * 10) / 10;

export default function PageCanvas(p: Props) {
  const svg = useRef<SVGSVGElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);

  const toPt = (e: React.PointerEvent): [number, number] => {
    const r = svg.current!.getBoundingClientRect();
    return [((e.clientX - r.left) / r.width) * p.page.width, ((e.clientY - r.top) / r.height) * p.page.height];
  };

  const hit = (x: number, y: number): Block | undefined => {
    // the smallest block under the pointer: text inside a box wins over the box
    const under = p.blocks.filter((b) => p.showKinds.has(b.kind) && x >= b.bbox[0] && x <= b.bbox[2] && y >= b.bbox[1] && y <= b.bbox[3]);
    return under.sort((a, b) => area(a.bbox) - area(b.bbox))[0];
  };

  const down = (e: React.PointerEvent) => {
    if (e.button !== 0) return;
    const pt = toPt(e);
    (e.target as Element).setPointerCapture?.(e.pointerId);
    if (p.tool === "draw") {
      setDrag({ mode: "draw", start: pt, now: pt });
      return;
    }
    const handle = (e.target as Element).getAttribute("data-handle");
    if (handle && p.selected) {
      const b = p.blocks.find((x) => x.id === p.selected)!;
      setDrag({ mode: "resize", id: b.id, corner: handle as "tl" | "br", start: pt, orig: [...b.bbox] as BBox });
      return;
    }
    // Alt+click keeps the selected (larger) block, so a box can be dragged by a point over its text
    const sel = p.blocks.find((x) => x.id === p.selected);
    const inSel = sel && pt[0] >= sel.bbox[0] && pt[0] <= sel.bbox[2] && pt[1] >= sel.bbox[1] && pt[1] <= sel.bbox[3];
    const b = e.altKey && inSel ? sel : hit(...pt);
    p.onSelect(b ? b.id : null);
    if (b) setDrag({ mode: "move", id: b.id, start: pt, orig: [...b.bbox] as BBox });
  };

  const move = (e: React.PointerEvent) => {
    if (!drag) return;
    const pt = toPt(e);
    if (drag.mode === "draw") {
      setDrag({ ...drag, now: pt });
      return;
    }
    const dx = pt[0] - drag.start[0];
    const dy = pt[1] - drag.start[1];
    if (Math.abs(dx) + Math.abs(dy) < 1.5) return;
    const o = drag.orig;
    let nb: BBox;
    if (drag.mode === "move") nb = [o[0] + dx, o[1] + dy, o[2] + dx, o[3] + dy];
    else if (drag.corner === "br") nb = [o[0], o[1], Math.max(o[0] + 2, o[2] + dx), Math.max(o[1] + 2, o[3] + dy)];
    else nb = [Math.min(o[2] - 2, o[0] + dx), Math.min(o[3] - 2, o[1] + dy), o[2], o[3]];
    p.onChange(drag.id, nb.map(r1) as BBox, false);
  };

  const up = () => {
    if (drag?.mode === "draw") {
      const [a, b] = [drag.start, drag.now];
      const bb: BBox = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])].map(r1) as BBox;
      if (bb[2] - bb[0] > 4 && bb[3] - bb[1] > 4) p.onDraw(bb);
    } else if (drag) {
      const b = p.blocks.find((x) => x.id === drag.id);
      if (b) p.onChange(b.id, b.bbox, true);
    }
    setDrag(null);
  };

  const sel = p.blocks.find((b) => b.id === p.selected);
  const visible = p.blocks.filter((b) => p.showKinds.has(b.kind)).sort((a, b) => area(b.bbox) - area(a.bbox));
  const hs = Math.max(4, p.page.width / 120);

  return (
    <div className="page-wrap" style={{ aspectRatio: `${p.page.width} / ${p.page.height}` }}>
      <img src={p.imageUrl} alt={`page ${p.page.number}`} draggable={false} />
      <svg
        ref={svg}
        viewBox={`0 0 ${p.page.width} ${p.page.height}`}
        className={`overlay tool-${p.tool}`}
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        data-testid="page-overlay"
      >
        {visible.map((b) => {
          const c = KIND_COLOR[b.kind] ?? "#888";
          const isSel = b.id === p.selected;
          const region = b.role === "header" || b.role === "footer";
          return (
            <rect
              key={b.id}
              data-block={b.id}
              x={b.bbox[0]} y={b.bbox[1]} width={b.bbox[2] - b.bbox[0]} height={Math.max(1, b.bbox[3] - b.bbox[1])}
              fill={isSel ? `${c}33` : region ? "#fde68a55" : b.kind === "box" || b.kind === "rule" ? "transparent" : `${c}14`}
              stroke={isSel ? "#111827" : c}
              strokeWidth={isSel ? 1.4 : 0.6}
              strokeDasharray={b.role === "hidden" ? "3 2" : b.kind === "box" ? "2 1.5" : undefined}
              opacity={b.role === "hidden" ? 0.5 : 1}
              vectorEffect="non-scaling-stroke"
            />
          );
        })}
        {sel && (
          <>
            <rect data-handle="tl" x={sel.bbox[0] - hs / 2} y={sel.bbox[1] - hs / 2} width={hs} height={hs} className="handle" />
            <rect data-handle="br" x={sel.bbox[2] - hs / 2} y={sel.bbox[3] - hs / 2} width={hs} height={hs} className="handle" />
          </>
        )}
        {drag?.mode === "draw" && (
          <rect
            x={Math.min(drag.start[0], drag.now[0])} y={Math.min(drag.start[1], drag.now[1])}
            width={Math.abs(drag.now[0] - drag.start[0])} height={Math.abs(drag.now[1] - drag.start[1])}
            fill="#2563eb22" stroke="#2563eb" strokeDasharray="4 2" vectorEffect="non-scaling-stroke"
          />
        )}
      </svg>
    </div>
  );
}
