import type { TelemetrySnapshot, WorkspaceView } from "../types";

interface SidebarProps {
  activeView: WorkspaceView;
  onSelectView: (view: WorkspaceView) => void;
  stagedCount: number;
  totalJobsCount: number;
  telemetry: TelemetrySnapshot | null;
  demoMode: boolean;
  onToggleDemoMode: () => void;
  onOpenProfileModal: () => void;
}

export function Sidebar({
  activeView,
  onSelectView,
  stagedCount,
  totalJobsCount,
  telemetry,
  demoMode,
  onToggleDemoMode,
  onOpenProfileModal,
}: SidebarProps) {
  const navItems: Array<{ id: WorkspaceView; code: string; label: string; badge: string }> = [
    { id: "queue", code: "01", label: "Review Queue", badge: String(stagedCount) },
    { id: "kanban", code: "02", label: "Pipeline Kanban", badge: String(totalJobsCount) },
    { id: "scout", code: "03", label: "Scout & Rules", badge: "LIVE" },
  ];

  const loadedModel =
    telemetry?.ollama.loaded_models && telemetry.ollama.loaded_models.length > 0
      ? telemetry.ollama.loaded_models[0].name || "Loaded"
      : telemetry?.ollama.cold_loading
      ? "Cold-loading..."
      : "Idle";

  const geminiFree = telemetry?.gemini.free;
  const geminiKey = geminiFree?.configured ? (telemetry?.gemini.active_key === "free" ? "FREE" : "PAID") : "";
  const geminiUsed = telemetry?.gemini.daily_requests ?? 0;
  const geminiCap = telemetry?.gemini.daily_limit ?? 500;
  const phaseLabel = (telemetry?.phase || "idle").toUpperCase();

  return (
    <aside className="wp-rail md:w-[248px] shrink-0 md:sticky md:top-3 md:h-[calc(100vh-1.5rem)] m-3 md:m-0 text-[var(--wp-ink)] p-4 flex flex-col justify-between gap-5">
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-2 px-1">
          <div className="flex items-center gap-2.5">
            <span className="wp-eclipse shrink-0 mx-1" aria-hidden="true" />
            <div>
              <div className="wp-display text-lg text-[var(--wp-ink)] leading-none">
                WayPoint
              </div>
              <div className="text-[11px] wp-mono text-[var(--wp-muted)] mt-1 whitespace-nowrap">LOCAL · CDP :9222</div>
            </div>
          </div>
          <span className="px-2 py-0.5 rounded-full bg-[var(--wp-done-mist)] text-[var(--wp-done)] text-[11px] wp-mono font-semibold tracking-wider">
            {demoMode ? "DEMO" : "LIVE"}
          </span>
        </div>

        <div className="space-y-2">
          <div className="px-2 text-[11px] mono-eyebrow text-[var(--wp-muted)]">WORKSPACE</div>
          <nav className="space-y-1" aria-label="Primary Workspace Navigation">
            {navItems.map((item) => {
              const active = activeView === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onSelectView(item.id)}
                  className={`tactile-btn w-full flex items-center justify-between gap-2 px-3.5 py-3 rounded-full text-[13px] font-medium cursor-pointer ${
                    active
                      ? "wp-pill-active"
                      : "bg-transparent text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] hover:bg-[var(--wp-stone)]"
                  }`}
                >
                  <span className="flex items-center gap-2 min-w-0">
                    <span
                      className={`wp-mono text-xs ${
                        active ? "text-white/70" : "text-[var(--wp-muted)]"
                      }`}
                    >
                      [{item.code}]
                    </span>
                    <span className="truncate">{item.label}</span>
                  </span>
                  <span
                    className={`px-1.5 py-0.5 rounded-full text-xs wp-mono shrink-0 ${
                      active
                        ? "bg-white/20 text-white font-semibold"
                        : "bg-[var(--wp-stone)] text-[var(--wp-muted)]"
                    }`}
                  >
                    {item.badge}
                  </span>
                </button>
              );
            })}
          </nav>
        </div>

        <div className="space-y-2">
          <div className="px-2 text-[11px] mono-eyebrow text-[var(--wp-muted)]">
            IDENTITY &amp; MEMORY
          </div>
          <button
            type="button"
            onClick={onOpenProfileModal}
            className="tactile-btn w-full flex items-center justify-between gap-2 px-3.5 py-3 rounded-full border border-[var(--wp-border)] bg-[var(--wp-stone)] hover:border-[var(--wp-brand)] text-[13px] font-medium text-[var(--wp-ink)] cursor-pointer"
          >
            <span>Profile &amp; Memory</span>
            <span className="text-[11px] wp-mono tracking-wider text-[var(--wp-brand)] font-semibold">VAULT</span>
          </button>
        </div>
      </div>

      <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-stone)] p-4 space-y-2.5">
        <div className="flex items-center justify-between text-xs wp-mono">
          <span className="text-[11px] mono-eyebrow text-[var(--wp-muted)]">Engine Health</span>
          <span className="text-[var(--wp-done)] font-semibold">{phaseLabel}</span>
        </div>

        <div className="space-y-1.5 text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[var(--wp-smoke)]">Ollama</span>
            <span className="wp-mono font-medium text-[var(--wp-ink)] truncate">
              {loadedModel}
            </span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-[var(--wp-smoke)]">Gemini{geminiKey ? ` · ${geminiKey}` : " Tier 4"}</span>
            <span className="wp-mono font-medium text-[var(--wp-ink)]">
              {geminiKey === "FREE" && geminiFree
                ? `${geminiFree.requests} / ${geminiFree.limit}`
                : `${geminiUsed} / ${geminiCap}`}
            </span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-[var(--wp-smoke)]">Submit Gate</span>
            <span className="wp-mono font-semibold text-[var(--wp-done)]">ARMED</span>
          </div>
        </div>

        <button
          type="button"
          onClick={onToggleDemoMode}
          className="tactile-btn w-full py-2 px-3 rounded-full border border-[var(--wp-border)] bg-[var(--wp-surface)] hover:border-[var(--wp-brand)] text-xs wp-mono flex items-center justify-between cursor-pointer"
        >
          <span className="text-[var(--wp-ink)]">Demo Mode</span>
          <span
            className={
              demoMode
                ? "text-[var(--wp-brand)] font-semibold"
                : "text-[var(--wp-muted)] font-medium"
            }
          >
            {demoMode ? "ON" : "OFF"}
          </span>
        </button>
      </div>
    </aside>
  );
}
