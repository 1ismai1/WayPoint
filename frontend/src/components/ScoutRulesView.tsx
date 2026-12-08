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
  { name: "SmartRecruiters", sub: "Coming later", live: false },
  { name: "Phenom", sub: "Coming later", live: false },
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
    : "No scan yet";

  const segBtn = (on: boolean) =>
    `px-3 py-1.5 rounded-full text-xs cursor-pointer transition ${
      on ? "wp-pill-active font-semibold" : "text-[var(--wp-smoke)] hover:text-[var(--wp-ink)]"
    }`;

  return (
    <div className="space-y-4">
      <section className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] shadow-card p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <h2 className="wp-section-title">Scanning</h2>
            <p className="text-sm text-[var(--wp-smoke)]">
              {scanNotice || daemonStatus.status_message || "Idle. Autopilot scans about every 45 minutes."}
            </p>
            <p className="text-xs text-[var(--wp-muted)]">
              {lastScoutLabel} · {jobs.length} jobs tracked
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {onGradeBatch && (
              <button
                type="button"
                onClick={onGradeBatch}
                disabled={gradeBusy || scanBusy || unscored === 0}
                title="AI-grade the next 10 jobs that have no score yet"
                className="tactile-btn px-3.5 py-2 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] hover:border-[var(--wp-brand)] disabled:opacity-50 text-[var(--wp-ink)] font-medium text-sm cursor-pointer"
              >
                {gradeBusy ? "Grading…" : `Grade next 10 · ${unscored} left`}
              </button>
            )}
            <button
              type="button"
              onClick={onScanNow}
              disabled={scanBusy}
              className="tactile-btn px-4 py-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white font-semibold text-sm cursor-pointer"
            >
              {scanBusy ? "Scanning…" : "Scan now"}
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-x-6 gap-y-3 pt-4 border-t border-[var(--wp-border)] text-sm">
          <div className="flex items-center justify-between gap-3">
            <span className="text-[var(--wp-ink)]">Autopilot</span>
            <button
              type="button"
              role="switch"
              aria-checked={daemonStatus.autopilot_enabled}
              aria-label="Autopilot"
              onClick={onToggleAutopilot}
              className="wp-switch cursor-pointer"
              data-on={daemonStatus.autopilot_enabled ? "true" : "false"}
            />
          </div>
          <div className="flex items-center justify-between gap-3">
            <span className="text-[var(--wp-ink)]" title="LinkedIn and Indeed searches through JobSpy">
              Search job boards
            </span>
            <button
              type="button"
              role="switch"
              aria-checked={daemonStatus.jobspy_enabled}
              aria-label="Search job boards"
              onClick={onToggleJobSpy}
              className="wp-switch cursor-pointer"
              data-on={daemonStatus.jobspy_enabled ? "true" : "false"}
            />
          </div>
          <div className="flex items-center justify-between gap-3">
            <span className="text-[var(--wp-ink)]">On autopilot</span>
            <div
              className="inline-flex rounded-full border border-[var(--wp-border)] p-0.5"
              role="group"
              aria-label="What autopilot does"
            >
              <button
                type="button"
                onClick={() => onSetLiveMode(true)}
                aria-pressed={daemonStatus.live_mode}
                title="Score new jobs, then open and fill one form"
                className={segBtn(daemonStatus.live_mode)}
              >
                Score + fill
              </button>
              <button
                type="button"
                onClick={() => onSetLiveMode(false)}
                aria-pressed={!daemonStatus.live_mode}
                title="Only score new jobs (for when you're away)"
                className={segBtn(!daemonStatus.live_mode)}
              >
                Score only
              </button>
            </div>
          </div>
        </div>
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <section className="lg:col-span-6 rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] shadow-card p-5 space-y-3">
          <h2 className="wp-section-title">Where it looks</h2>
          <ul className="grid grid-cols-1 sm:grid-cols-2 gap-x-6">
            {PORTAL_GRID.map((p) => (
              <li
                key={p.name}
                className={`py-2 border-b border-[var(--wp-border)] ${p.live ? "" : "opacity-55"}`}
              >
                <div className="text-sm text-[var(--wp-ink)]">{p.name}</div>
                <div className="text-xs text-[var(--wp-muted)] truncate">{p.sub}</div>
              </li>
            ))}
          </ul>
        </section>

        <section className="lg:col-span-6 rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] shadow-card p-5 space-y-4">
          <h2 className="wp-section-title">Models and rules</h2>

          <dl className="text-sm divide-y divide-[var(--wp-border)]">
            <div className="flex items-center justify-between gap-3 py-2">
              <dt className="text-[var(--wp-smoke)]">Scores jobs and drafts answers</dt>
              <dd className="text-[var(--wp-ink)] font-medium">qwen4:35b-a3b</dd>
            </div>
            <div className="flex items-center justify-between gap-3 py-2">
              <dt className="text-[var(--wp-smoke)]">Picks answers in forms</dt>
              <dd className="text-[var(--wp-ink)] font-medium">qwen3:8b</dd>
            </div>
          </dl>

          <div className="space-y-1.5 text-sm">
            <div className="text-[var(--wp-ink)] font-medium">Always rejected</div>
            <ul className="space-y-1 text-[var(--wp-smoke)] list-disc pl-5">
              <li>Terms other than 4 or 8 months (12 and 16-month roles are skipped)</li>
              <li>Defense and military contractors, before any scoring</li>
            </ul>
          </div>
        </section>
      </div>
    </div>
  );
}
