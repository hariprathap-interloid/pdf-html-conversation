import { useEffect, useRef, useState } from "react";
import { api, filesBase, fitZoom, withBase, type Job } from "../api";

/** Read-only preview of the document (scripts never run: sandbox without allow-scripts). */
export function DocFrame({ pid, html, page, highlight, className = "" }: {
  pid: string; html: string; page?: number; highlight?: string | null; className?: string;
}) {
  const ref = useRef<HTMLIFrameElement>(null);
  const scroll = () => {
    const doc = ref.current?.contentDocument;
    if (!doc) return;
    doc.querySelectorAll("[data-editor-hl]").forEach((e) => e.removeAttribute("data-editor-hl"));
    let target: Element | null = null;
    if (highlight) {
      target = doc.querySelector(`[data-sec="${CSS.escape(highlight)}"]`);
      target?.setAttribute("data-editor-hl", "");
    }
    if (!target && page) target = doc.querySelector(`section.page[data-src-page="${page}"]`);
    target?.scrollIntoView({ block: "start" });
  };
  useEffect(scroll, [page, highlight]);
  useEffect(() => {
    const ro = new ResizeObserver(() => fitZoom(ref.current));
    if (ref.current) ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  const style = `<style>[data-editor-hl]{outline:2px solid #6366f1;outline-offset:2px}</style>`;
  return (
    <iframe ref={ref} title="document" sandbox="allow-same-origin" onLoad={() => { fitZoom(ref.current); scroll(); }}
            srcDoc={withBase(html, filesBase(pid)).replace(/<\/head>/i, style + "</head>")}
            className={`h-full w-full border-0 bg-slate-200 ${className}`} />
  );
}

/** Poll one job until it finishes. Change `refresh` to fetch a finished job again (after apply/revert). */
export function useJob(jobId: string | null, onChange?: (j: Job) => void, refresh = 0) {
  const [job, setJob] = useState<Job | null>(null);
  const cb = useRef(onChange);
  cb.current = onChange;
  useEffect(() => {
    if (!jobId) { setJob(null); return; }
    let stop = false, timer = 0;
    const tick = async () => {
      try {
        const j = await api.job(jobId);
        if (stop) return;
        setJob(j);
        cb.current?.(j);
        if (j.state === "queued" || j.state === "running") timer = window.setTimeout(tick, 1000);
      } catch {
        if (!stop) timer = window.setTimeout(tick, 3000);
      }
    };
    tick();
    return () => { stop = true; clearTimeout(timer); };
  }, [jobId, refresh]);
  return job;
}

export const STATUS_STYLE: Record<string, string> = {
  pending: "bg-slate-100 text-slate-600", running: "bg-amber-100 text-amber-800 animate-pulse",
  ai: "bg-emerald-100 text-emerald-800", failed: "bg-rose-100 text-rose-700", skipped: "bg-slate-100 text-slate-500",
  cancelled: "bg-slate-100 text-slate-500", reverted: "bg-sky-100 text-sky-800",
};
export const STATUS_TEXT: Record<string, string> = {
  pending: "waiting", running: "writing…", ai: "AI version", failed: "kept code version", skipped: "skipped",
  cancelled: "cancelled", reverted: "code version",
};

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: React.ReactNode; wide?: boolean }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-6" onClick={onClose}>
      <div className={`card flex max-h-full w-full flex-col ${wide ? "max-w-5xl" : "max-w-2xl"}`} onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center border-b border-slate-200 px-4 py-2.5">
          <div className="flex-1 text-sm font-semibold text-slate-800">{title}</div>
          <button className="btn btn-sm" onClick={onClose}>Close</button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-4">{children}</div>
      </div>
    </div>
  );
}
