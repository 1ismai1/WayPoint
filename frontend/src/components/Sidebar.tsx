import type { WorkspaceView } from "../types";

interface SidebarProps {
  activeView: WorkspaceView;
  onSelectView: (view: WorkspaceView) => void;
  stagedCount: number;
  totalJobsCount: number;
  vramGb: string;
  demoMode: boolean;
  onToggleDemoMode: () => void;
  onOpenProfileModal: () => void;
}

export function Sidebar({
  activeView,
  onSelectView,
  stagedCount,
  totalJobsCount,
  vramGb,
  demoMode,
  onToggleDemoMode,
  onOpenProfileModal,
}: SidebarProps) {
  const navItems: Array<{ id: WorkspaceView; code: string; label: string; badge: string }> = [
    { id: "queue", code: "01", label: "Review Queue", badge: String(stagedCount) },
    { id: "kanban", code: "02", label: "Pipeline Kanban", badge: String(totalJobsCount) },
    { id: "scout", code: "03", label: "Scout & Rules", badge: "LIVE" },
  ];

  const numericVram = parseFloat(vramGb) || 0;
  const vramPct = Math.max(4, Math.min(100, Math.round((numericVram / 16) * 100)));

  return (
    <aside className="md:w-[244px] shrink-0 border-b md:border-b-0 md:border-r border-[#2A0E2F] bg-[#3C1642] text-white p-4 flex flex-col justify-between gap-5 grain-panel">
      <div className="space-y-6">
        <div className="flex items-center gap-2.5 px-1">
          <div className="w-9 h-9 rounded-[6px] bg-[#086375] border border-[#1DD3B0]/60 flex items-center justify-center font-mono font-bold text-sm text-white relative">
            C
            <span className="w-2 h-2 rounded-full bg-[#1DD3B0] absolute top-1 right-1" />
          </div>
          <div>
            <div className="text-sm font-semibold tracking-tight text-white leading-none">
              CareerOps
            </div>
            <div className="text-xs font-mono text-[#1DD3B0] mt-1">LOCAL · $0 API</div>
          </div>
        </div>

        <div className="space-y-2">
          <div className="px-2 text-xs font-mono mono-eyebrow text-white/65">WORKSPACE</div>
          <nav className="space-y-1.5" aria-label="Primary Workspace Navigation">
            {navItems.map((item) => {
              const active = activeView === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onSelectView(item.id)}
                  className={`w-full flex items-center justify-between gap-2 px-3 py-2.5 rounded-[6px] text-xs font-medium transition cursor-pointer ${
                    active
                      ? "bg-[#086375] text-white border border-[#1DD3B0]"
                      : "text-white/80 hover:text-white hover:bg-white/10 border border-transparent"
                  }`}
                >
                  <span className="flex items-center gap-2 min-w-0">
                    <span
                      className={`font-mono text-xs ${
                        active ? "text-[#1DD3B0]" : "text-white/60"
                      }`}
                    >
                      [{item.code}]
                    </span>
                    <span className="truncate">{item.label}</span>
                  </span>
                  {active ? (
                    <span className="w-2 h-2 rounded-full bg-[#1DD3B0] shrink-0" />
                  ) : (
                    <span className="text-xs font-mono text-white/65">{item.badge}</span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>

        <div className="space-y-2">
          <div className="px-2 text-xs font-mono mono-eyebrow text-white/65">IDENTITY &amp; MEMORY</div>
          <button
            type="button"
            onClick={onOpenProfileModal}
            className="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-[6px] border border-[#54215C] bg-[#2A0E2F]/80 hover:border-[#1DD3B0] text-xs font-mono text-white transition cursor-pointer"
          >
            <span>Profile &amp; Memory</span>
            <span className="text-[#1DD3B0]">PII / KEYRING</span>
          </button>
        </div>

        <div className="rounded-[8px] border border-[#54215C] bg-[#2A0E2F]/70 p-3 space-y-1.5 text-xs">
          <div className="font-mono text-[#1DD3B0]">ENGINE CONTRACT</div>
          <div className="text-white/85">career-ops + FastAPI WAL</div>
          <div className="text-white/70 font-mono">Workday · iCIMS · Tesla</div>
        </div>
      </div>

      <div className="rounded-[8px] border border-[#1DD3B0]/40 bg-[#086375] p-3.5 text-white space-y-2.5 grain-panel">
        <div className="flex items-center justify-between text-xs font-mono">
          <span className="text-[#1DD3B0] font-semibold">LOCAL GPU · $0 API</span>
          <span className="text-white/80">5m TTL</span>
        </div>
        <div>
          <div className="text-xs font-semibold">RTX 5060 Ti · 16 GB</div>
          <div className="text-xs font-mono text-[#1DD3B0] tabular-nums mt-0.5">
            {vramGb} / 16.0 GB VRAM
          </div>
        </div>
        <div className="w-full h-1.5 rounded bg-[#2A0E2F]/60 overflow-hidden">
          <div
            className="h-full rounded bg-[#1DD3B0] transition-all duration-300"
            style={{ width: `${vramPct}%` }}
          />
        </div>
        <div className="text-xs font-mono text-white/85">Qwen4-35B-A3B + qwen3:8b</div>
        <button
          type="button"
          onClick={onToggleDemoMode}
          className="w-full py-1.5 px-2.5 rounded-[5px] border border-[#1DD3B0]/50 bg-[#3C1642] hover:bg-[#2A0E2F] text-xs font-mono flex items-center justify-between cursor-pointer transition"
        >
          <span className="text-white">Demo Mode</span>
          <span className={demoMode ? "text-[#1DD3B0] font-semibold" : "text-white/60"}>
            {demoMode ? "ON" : "OFF"}
          </span>
        </button>
      </div>
    </aside>
  );
}
