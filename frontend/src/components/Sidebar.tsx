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
  const navItems: Array<{ id: WorkspaceView; label: string; badge: string }> = [
    { id: "queue", label: "Review queue", badge: stagedCount > 0 ? String(stagedCount) : "" },
    { id: "kanban", label: "Pipeline", badge: totalJobsCount > 0 ? String(totalJobsCount) : "" },
    { id: "scout", label: "Scout & rules", badge: "" },
  ];

  const loadedModel =
    telemetry?.ollama.loaded_models && telemetry.ollama.loaded_models.length > 0
      ? telemetry.ollama.loaded_models[0].name || "Loaded"
      : telemetry?.ollama.cold_loading
      ? "Cold-loading..."
      : "Idle";

  const geminiFree = telemetry?.gemini.free;
  const geminiKey = geminiFree?.configured ? (telemetry?.gemini.active_key === "free" ? "free" : "paid") : "";
  const geminiUsed = telemetry?.gemini.daily_requests ?? 0;
  const geminiCap = telemetry?.gemini.daily_limit ?? 500;

  return (
    <aside className="wp-rail md:w-[232px] shrink-0 md:sticky md:top-3 md:h-[calc(100vh-1.5rem)] m-3 md:m-0 text-[var(--wp-ink)] p-4 flex flex-col justify-between gap-5">
      <div className="space-y-7">
        <div className="flex items-center gap-2.5 px-1 pt-1">
          <span className="wp-eclipse shrink-0 mx-1" aria-hidden="true" />
          <div className="wp-display text-lg text-[var(--wp-ink)] leading-none">WayPoint</div>
        </div>

        <nav className="space-y-1" aria-label="Primary Workspace Navigation">
          {navItems.map((item) => {
            const active = activeView === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelectView(item.id)}
                aria-current={active ? "page" : undefined}
                className={`tactile-btn w-full flex items-center justify-between gap-2 px-4 py-2.5 rounded-full text-[13.5px] font-medium cursor-pointer ${
                  active
                    ? "wp-pill-active"
                    : "bg-transparent text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] hover:bg-[var(--wp-stone)]"
                }`}
              >
                <span className="truncate">{item.label}</span>
                {item.badge && (
                  <span
                    className={`text-xs tabular-nums shrink-0 ${
                      active ? "text-white/80" : "text-[var(--wp-muted)]"
                    }`}
                  >
                    {item.badge}
                  </span>
                )}
              </button>
            );
          })}

          <button
            type="button"
            onClick={onOpenProfileModal}
            className="tactile-btn w-full flex items-center px-4 py-2.5 rounded-full text-[13.5px] font-medium cursor-pointer bg-transparent text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] hover:bg-[var(--wp-stone)]"
          >
            Profile &amp; Memory
          </button>
        </nav>
      </div>

      <div className="px-2 space-y-2 text-xs">
        <div className="flex items-center justify-between gap-2 text-[var(--wp-muted)]">
          <span>Local model</span>
          <span className="text-[var(--wp-smoke)] truncate">{loadedModel}</span>
        </div>
        <div className="flex items-center justify-between gap-2 text-[var(--wp-muted)]">
          <span>Gemini{geminiKey ? ` (${geminiKey})` : ""}</span>
          <span className="text-[var(--wp-smoke)] tabular-nums">
            {geminiKey === "free" && geminiFree
              ? `${geminiFree.requests} / ${geminiFree.limit}`
              : `${geminiUsed} / ${geminiCap}`}
          </span>
        </div>
        <div className="flex items-center justify-between gap-2 text-[var(--wp-muted)]">
          <span>Submit</span>
          <span className="text-[var(--wp-smoke)]" title="WayPoint never presses Submit. You always do.">
            Always you
          </span>
        </div>
        <div className="flex items-center justify-between gap-2 pt-2 mt-1 border-t border-[var(--wp-border)] text-[var(--wp-muted)]">
          <span>Show demo data</span>
          <button
            type="button"
            role="switch"
            aria-checked={demoMode}
            aria-label="Show demo data"
            onClick={onToggleDemoMode}
            className="wp-switch cursor-pointer"
            data-on={demoMode ? "true" : "false"}
          />
        </div>
      </div>
    </aside>
  );
}
