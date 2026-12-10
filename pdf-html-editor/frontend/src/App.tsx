import { useEffect, useState } from "react";
import { api, type Project } from "./api";
import UploadStep from "./steps/Upload";
import ConvertStep from "./steps/Convert";
import EditStep from "./steps/Edit";

const STEPS = [
  { n: 1, title: "Upload", sub: "PDF" },
  { n: 2, title: "Convert", sub: "to HTML" },
  { n: 3, title: "Edit", sub: "and refine" },
  { n: 4, title: "Map data", sub: "next phase" },
  { n: 5, title: "Preview", sub: "next phase" },
  { n: 6, title: "Export", sub: "next phase" },
];

export default function App() {
  const [project, setProject] = useState<Project | null>(null);
  const [step, setStep] = useState(1);

  // reopen the project from the URL (#<id>/<step>) after a reload
  useEffect(() => {
    const [id, s] = location.hash.slice(1).split("/");
    if (id) api.project(id).then((p) => { setProject(p); setStep(Number(s) || (p.converted ? 3 : 2)); }).catch(() => {});
  }, []);
  useEffect(() => {
    history.replaceState(null, "", project ? `#${project.id}/${step}` : "#");
  }, [project, step]);

  const open = (p: Project, s?: number) => { setProject(p); setStep(s ?? (p.converted ? 3 : 2)); };
  const canGo = (n: number) => n === 1 || (n === 2 && !!project) || (n === 3 && !!project?.converted);

  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-6 border-b border-slate-200 bg-white px-5 py-2.5">
        <div className="shrink-0">
          <div className="text-sm font-bold text-slate-800">PDF → HTML editor</div>
          <div className="max-w-56 truncate text-xs text-slate-500">{project ? project.file : "no document open"}</div>
        </div>
        <nav className="flex flex-1 items-center gap-1 overflow-x-auto">
          {STEPS.map((s, i) => {
            const active = s.n === step, ok = canGo(s.n), later = s.n > 3;
            return (
              <div key={s.n} className="flex items-center">
                {i > 0 && <div className="mx-1 h-px w-5 bg-slate-300" />}
                <button
                  disabled={!ok}
                  onClick={() => setStep(s.n)}
                  title={later ? "Coming in the next phase" : undefined}
                  className={`flex items-center gap-2 rounded-md px-2.5 py-1.5 text-left ${active ? "bg-indigo-50" : "hover:bg-slate-50"} disabled:cursor-not-allowed disabled:hover:bg-transparent`}
                >
                  <span className={`flex h-6 w-6 items-center justify-center rounded-full text-xs font-bold ${active ? "bg-indigo-600 text-white" : ok ? "bg-slate-200 text-slate-700" : "bg-slate-100 text-slate-400"}`}>{s.n}</span>
                  <span className="leading-tight">
                    <span className={`block text-sm font-medium ${ok ? "text-slate-800" : "text-slate-400"}`}>{s.title}</span>
                    <span className="block text-[11px] text-slate-400">{s.sub}</span>
                  </span>
                </button>
              </div>
            );
          })}
        </nav>
      </header>
      <main className="min-h-0 flex-1">
        {step === 1 && <UploadStep current={project} onOpen={open} />}
        {step === 2 && project && <ConvertStep project={project} onProject={setProject} onDone={() => setStep(3)} />}
        {step === 3 && project && <EditStep project={project} />}
      </main>
    </div>
  );
}
