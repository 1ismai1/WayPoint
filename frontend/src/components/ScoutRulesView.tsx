import type { DaemonStatus, Job } from "../types";

interface ScoutRulesViewProps {
  jobs: Job[];
  daemonStatus: DaemonStatus;
  scanBusy: boolean;
  gradeBusy?: boolean;
  scanNotice: string;
  onToggleAutopilot: () => void;
  onSetLiveMode: (live: boolean) => void;
  onToggleJobSpy: () => void;
  onScanNow: () => void;
  onGradeBatch?: () => void;
}

const PORTAL_GRID = [
  { name: "Workday", sub: "*.myworkdayjobs.com", live: true },
  { name: "Greenhouse", sub: "boards.greenhouse.io", live: true },
  { name: "Lever", sub: "jobs.lever.co", live: true },
  { name: "Ashby", sub: "jobs.ashbyhq.com", live: true },
  { name: "AMD iCIMS", sub: "careers.amd.com", live: true },
  { name: "Tesla Portal", sub: "tesla.com/careers", live: true },
  { name: "Eightfold", sub: "*.eightfold.ai", live: true },
  { name: "SmartRecruiters", sub: "Queued Phase 2", live: false },
  { name: "Phenom", sub: "Queued Phase 2", live: false },
];

export function ScoutRulesView({
  jobs,
  daemonStatus,
  scanBusy,
  gradeBusy = false,
  scanNotice,
  onToggleAutopilot,
  onSetLiveMode,
  onToggleJobSpy,
  onScanNow,
  onGradeBatch,
}: ScoutRulesViewProps) {
  const unscored = daemonStatus.unscored_count ?? 0;
  const lastScoutLabel = daemonStatus.last_scout_at
    ? `Last scan: ${new Date(daemonStatus.last_scout_at).toLocaleTimeString()}`
    : "No scan yet this session";

  return (
    <div className="space-y-4">
      <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] p-4 flex flex-wrap items-center justify-between gap-3 shadow-card">
        <div className="space-y-1">
          <div className="text-xs wp-mono mono-eyebrow text-[var(--wp-brand)] font-semibold">
            [03] AUTOPILOT DAEMON &amp; VRAM-BATCHED WORKER
          </div>
          <div className="text-xs wp-mono text-[var(--wp-ink)]">
            {scanNotice || daemonStatus.status_message || "Idle · 45m ±10m jitter"}
          </div>
          <div className="text-xs wp-mono text-[var(--wp-muted)]">
            {lastScoutLabel} · {jobs.length} total tracked
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onToggleAutopilot}
            className={`tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] border text-xs wp-mono cursor-pointer ${
              daemonStatus.autopilot_enabled
                ? "bg-[var(--wp-done-mist)] text-[var(--wp-done)] border-[var(--wp-done)]/40 font-semibold"
                : "bg-[var(--wp-stone)] text-[var(--wp-smoke)] border-[var(--wp-border)]"
            }`}
          >
            Autopilot: {daemonStatus.autopilot_enabled ? "ON" : "OFF"}
          </button>

          <button
            type="button"
            onClick={() => onSetLiveMode(!daemonStatus.live_mode)}
            className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] hover:border-[var(--wp-brand)] text-xs wp-mono text-[var(--wp-ink)] cursor-pointer"
          >
            Mode: {daemonStatus.live_mode ? "LIVE" : "AFK"}
          </button>

          <button
            type="button"
            onClick={onToggleJobSpy}
            className={`tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] border text-xs wp-mono cursor-pointer ${
              daemonStatus.jobspy_enabled
                ? "bg-[var(--wp-brand-mist)] text-[var(--wp-brand)] border-[var(--wp-brand)]/40 font-semibold"
                : "bg-[var(--wp-stone)] text-[var(--wp-smoke)] border-[var(--wp-border)]"
            }`}
          >
            JobSpy: {daemonStatus.jobspy_enabled ? "ON" : "OFF"}
          </button>

          <button
            type="button"
            onClick={onScanNow}
            disabled={scanBusy}
            className="tactile-btn px-4 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white font-semibold text-xs wp-mono cursor-pointer"
          >
            {scanBusy ? "SCANNING..." : "SCAN NOW"}
          </button>

          {onGradeBatch && (
            <button
              type="button"
              onClick={onGradeBatch}
              disabled={gradeBusy || scanBusy || unscored === 0}
              title="AI-grade the next 10 jobs that have no score yet"
              className="tactile-btn px-3.5 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-ink)] hover:opacity-90 disabled:opacity-50 text-[var(--wp-canvas)] font-semibold text-xs wp-mono cursor-pointer"
            >
              {gradeBusy ? "GRADING..." : `GRADE 10 JOBS · ${unscored} left`}
            </button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-6 rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card">
          <div className="px-4 py-2.5 bg-[var(--wp-stone)] border-b border-[var(--wp-border)] flex items-center justify-between">
            <span className="text-xs wp-mono mono-eyebrow font-semibold text-[var(--wp-ink)]">
              [03] SUPPORTED PORTALS (portals.yml)
            </span>
            <span className="text-xs wp-mono text-[var(--wp-muted)]">scan.mjs · 45m ±10m</span>
          </div>

          <div className="p-4 grid grid-cols-1 sm:grid-cols-3 gap-2.5">
            {PORTAL_GRID.map((p) => (
              <div
                key={p.name}
                className={`p-3 rounded-[var(--wp-r-md)] bg-[var(--wp-canvas)] ${
                  p.live
                    ? "border border-[var(--wp-done)]/45"
                    : "border border-[var(--wp-border)] opacity-65"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="text-xs font-semibold text-[var(--wp-ink)]">{p.name}</span>
                  <span
                    className={`px-1.5 py-0.5 rounded-full wp-mono text-xs font-semibold ${
                      p.live
                        ? "bg-[var(--wp-done-mist)] text-[var(--wp-done)]"
                        : "bg-[var(--wp-stone)] text-[var(--wp-muted)]"
                    }`}
                  >
                    {p.live ? "LIVE" : "NEXT"}
                  </span>
                </div>
                <div className="text-xs wp-mono mt-1 truncate text-[var(--wp-muted)]">{p.sub}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="lg:col-span-6 rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card">
          <div className="px-4 py-2.5 bg-[var(--wp-stone)] border-b border-[var(--wp-border)] flex items-center justify-between">
            <span className="text-xs wp-mono mono-eyebrow font-semibold text-[var(--wp-ink)]">
              [03] PURE OLLAMA &amp; DEALBREAKERS
            </span>
            <span className="text-xs wp-mono text-[var(--wp-muted)]">OLLAMA_KEEP_ALIVE=5m</span>
          </div>

          <div className="p-4 space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
              <div className="p-3 rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-canvas)]">
                <div className="wp-mono font-semibold text-[var(--wp-brand)]">
                  qwen4:35b-a3b
                </div>
                <div className="text-[var(--wp-smoke)] mt-0.5">Fit Scoring &amp; Q&amp;A Drafting</div>
              </div>
              <div className="p-3 rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-canvas)]">
                <div className="wp-mono font-semibold text-[var(--wp-done)]">qwen3:8b (temp 0.0)</div>
                <div className="text-[var(--wp-smoke)] mt-0.5">Tier 2 Field Selection</div>
              </div>
            </div>

            <div className="p-3 rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] text-xs text-[var(--wp-ink)] space-y-1">
              <div className="wp-mono text-[var(--wp-brand)] font-semibold">
                HARD GATEKEEPER RULES
              </div>
              <div>• Term Length: 4-month or 8-month ONLY (12/16-mo auto-rejected)</div>
              <div>• Blocklist: Defense &amp; military contractors rejected before scoring</div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
