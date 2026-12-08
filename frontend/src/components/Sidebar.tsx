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

  const geminiUsed = telemetry?.gemini.daily_requests ?? 0;
  const geminiCap = telemetry?.gemini.daily_limit ?? 500;
  const phaseLabel = (telemetry?.phase || "idle").toUpperCase();

  return (
    <aside className="md:w-[244px] shrink-0 border-b md:border-b-0 md:border-r border-[var(--wp-border)] bg-[var(--wp-surface)] text-[var(--wp-ink)] p-4 flex flex-col justify-between gap-5">
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-2 px-1">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-[5px] bg-[var(--wp-brand)] flex items-center justify-center wp-mono font-bold text-sm text-white relative shadow-card">
              W
              <span className="w-2 h-2 rounded-full bg-white/90 absolute top-1 right-1" />
            </div>
            <div>
              <div className="wp-display text-base font-semibold tracking-tight text-[var(--wp-ink)] leading-none">
                WayPoint
              </div>
              <div className="text-xs wp-mono text-[var(--wp-muted)] mt-1">LOCAL · CDP :9222</div>
            </div>
          </div>
          <span className="px-1.5 py-0.5 rounded-[3px] bg-[var(--wp-done-mist)] text-[var(--wp-done)] text-xs wp-mono font-semibold">
            {demoMode ? "DEMO" : "LIVE"}
          </span>
        </div>

        <div className="space-y-2">
          <div className="px-2 text-xs wp-mono mono-eyebrow text-[var(--wp-muted)]">WORKSPACE</div>
          <nav className="space-y-1" aria-label="Primary Workspace Navigation">
            {navItems.map((item) => {
              const active = activeView === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onSelectView(item.id)}
                  className={`tactile-btn w-full flex items-center justify-between gap-2 px-3 py-2.5 rounded-[5px] text-xs font-medium cursor-pointer border ${
                    active
                      ? "bg-[var(--wp-ink)] text-[var(--wp-canvas)] border-[var(--wp-ink)]"
                      : "bg-transparent text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] hover:bg-[var(--wp-stone)] border-transparent"
                  }`}
                >
                  <span className="flex items-center gap-2 min-w-0">
                    <span
                      className={`wp-mono text-xs ${
                        active ? "text-[var(--wp-canvas)]/75" : "text-[var(--wp-muted)]"
                      }`}
                    >
                      [{item.code}]
                    </span>
                    <span className="truncate">{item.label}</span>
                  </span>
                  <span
                    className={`px-1.5 py-0.5 rounded-[3px] text-xs wp-mono shrink-0 ${
                      active
                        ? "bg-[var(--wp-brand)] text-white font-semibold"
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
          <div className="px-2 text-xs wp-mono mono-eyebrow text-[var(--wp-muted)]">
            IDENTITY &amp; MEMORY
          </div>
          <button
            type="button"
            onClick={onOpenProfileModal}
            className="tactile-btn w-full flex items-center justify-between gap-2 px-3 py-2.5 rounded-[5px] border border-[var(--wp-border)] bg-[var(--wp-canvas)] hover:border-[var(--wp-brand)] text-xs wp-mono text-[var(--wp-ink)] cursor-pointer"
          >
            <span>Profile &amp; Memory</span>
            <span className="text-[var(--wp-brand)] font-semibold">VAULT</span>
          </button>
        </div>
      </div>

      <div className="rounded-[6px] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3.5 space-y-2.5">
        <div className="flex items-center justify-between text-xs wp-mono">
          <span className="text-[var(--wp-muted)] font-semibold uppercase">Engine Health</span>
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
            <span className="text-[var(--wp-smoke)]">Gemini Tier 4</span>
            <span className="wp-mono font-medium text-[var(--wp-ink)]">
              {geminiUsed} / {geminiCap}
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
          className="tactile-btn w-full py-1.5 px-2.5 rounded-[4px] border border-[var(--wp-border)] bg-[var(--wp-surface)] hover:border-[var(--wp-brand)] text-xs wp-mono flex items-center justify-between cursor-pointer"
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
