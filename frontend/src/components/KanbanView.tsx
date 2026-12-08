import type { Job, JobStatus } from "../types";
import { safeExternalUrl } from "../utils/url";

interface KanbanViewProps {
  jobs: Job[];
  errorMessage?: string;
  scoringPending?: number;
  onInspectJob: (jobId: number) => void;
  onTransitionStatus: (jobId: number, status: JobStatus) => Promise<void> | void;
  onRejectJob?: (jobId: number) => Promise<void> | void;
}

const KANBAN_COLUMNS: Array<{
  key: JobStatus;
  title: string;
  accentVar: string;
  statuses: JobStatus[];
}> = [
  { key: "SCOUTED", title: "Scouted", accentVar: "var(--wp-muted)", statuses: ["SCOUTED"] },
  {
    key: "READY_FOR_REVIEW",
    title: "Ready for Review",
    accentVar: "var(--wp-brand)",
    statuses: ["READY_FOR_REVIEW", "FILLING", "AWAITING_SUBMIT"],
  },
  {
    key: "NEEDS_HUMAN_AUTH",
    title: "Needs You",
    accentVar: "var(--wp-warn)",
    statuses: ["NEEDS_HUMAN_AUTH", "SKIPPED"],
  },
  { key: "SUBMITTED", title: "Submitted", accentVar: "var(--wp-done)", statuses: ["SUBMITTED"] },
  { key: "INTERVIEW", title: "Interview", accentVar: "var(--wp-done)", statuses: ["INTERVIEW"] },
];

export function KanbanView({
  jobs,
  errorMessage,
  scoringPending = 0,
  onInspectJob,
  onTransitionStatus,
  onRejectJob,
}: KanbanViewProps) {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs wp-mono mono-eyebrow text-[var(--wp-ink)] font-semibold">
          [02] APPLICATION PIPELINE · CLICK ANY CARD TO INSPECT
        </div>
        <div className="text-xs wp-mono text-[var(--wp-smoke)]">
          {scoringPending > 0
            ? `${scoringPending} jobs waiting to be scored on the next scan`
            : "Validates SQLite state machine transitions"}
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="p-2.5 rounded-[var(--wp-r-md)] border border-[var(--wp-danger)]/40 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] text-xs wp-mono"
        >
          {errorMessage}
        </div>
      )}

      <div className="overflow-x-auto pb-2">
        <div className="grid grid-cols-1 md:grid-cols-3 xl:grid-cols-5 gap-3 min-w-[940px] xl:min-w-0">
          {KANBAN_COLUMNS.map((col) => {
            const items = jobs.filter((j) => col.statuses.includes(j.status));
            return (
              <div
                key={col.key}
                data-testid={`kanban-col-${col.key}`}
                className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card flex flex-col"
                style={{ borderTopWidth: "3px", borderTopColor: col.accentVar }}
              >
                <div className="px-3.5 py-2.5 border-b border-[var(--wp-border)] bg-[var(--wp-surface)] flex items-center justify-between">
                  <span className="text-xs font-semibold text-[var(--wp-ink)]">{col.title}</span>
                  <span className="px-2 py-0.5 rounded-full bg-[var(--wp-stone)] text-xs wp-mono text-[var(--wp-smoke)] font-semibold">
                    {items.length}
                  </span>
                </div>

                <div className="p-2.5 space-y-2 bg-[var(--wp-canvas)] min-h-[180px] flex-1">
                  {items.length === 0 ? (
                    <div className="text-xs wp-mono text-[var(--wp-muted)] py-8 text-center">
                      Empty
                    </div>
                  ) : (
                    items.map((j) => {
                      const termText =
                        j.term_months && j.term_months !== "unknown"
                          ? `${j.term_months}-month`
                          : "Term ?";
                      return (
                        <div
                          key={j.id}
                          className="rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-surface)] hover:border-[var(--wp-brand)] transition overflow-hidden"
                        >
                          <button
                            type="button"
                            onClick={() => onInspectJob(j.id)}
                            className="w-full text-left p-3 cursor-pointer"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-xs font-semibold text-[var(--wp-ink)] truncate">
                                {j.company}
                              </span>
                              <span className="text-xs wp-mono font-semibold text-[var(--wp-brand)] tabular-nums shrink-0">
                                {j.fit_score != null ? `Fit ${j.fit_score}/100` : "Not scored"}
                                {j.user_fit_score != null ? ` · You ${j.user_fit_score}` : ""}
                              </span>
                            </div>
                            <div className="text-xs text-[var(--wp-smoke)] mt-1 line-clamp-2">
                              {j.title}
                            </div>
                            <div className="flex items-center justify-between gap-1 mt-2 text-xs wp-mono text-[var(--wp-muted)]">
                              <span>{(j.ats_type || "workday").toUpperCase()}</span>
                              <span>{termText}</span>
                            </div>
                          </button>

                          <div className="px-3 pb-2 -mt-1">
                            <a
                              href={safeExternalUrl(j.url)}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="text-xs wp-mono text-[var(--wp-brand)] underline hover:text-[var(--wp-brand-deep)]"
                            >
                              Open posting ↗
                            </a>
                          </div>

                          {j.status === "SCOUTED" && (
                            <div className="px-3 pb-2.5 pt-1.5 border-t border-[var(--wp-border)] bg-[var(--wp-stone)] flex gap-1.5">
                              <button
                                type="button"
                                onClick={() => onTransitionStatus(j.id, "READY_FOR_REVIEW")}
                                className="tactile-btn flex-1 py-1 px-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white text-xs wp-mono font-medium cursor-pointer"
                              >
                                Promote -&gt; Review
                              </button>
                              {onRejectJob && (
                                <button
                                  type="button"
                                  onClick={() => onRejectJob(j.id)}
                                  title="Reject this job"
                                  aria-label={`Reject ${j.company} ${j.title}`}
                                  className="tactile-btn px-2.5 py-1 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] text-[var(--wp-muted)] text-xs wp-mono cursor-pointer hover:bg-[var(--wp-danger)] hover:border-[var(--wp-danger)] hover:text-white"
                                >
                                  ✕
                                </button>
                              )}
                            </div>
                          )}

                          {j.status === "SUBMITTED" && (
                            <div className="px-3 pb-2.5 pt-1.5 border-t border-[var(--wp-border)] bg-[var(--wp-stone)]">
                              <button
                                type="button"
                                onClick={() => onTransitionStatus(j.id, "INTERVIEW")}
                                className="tactile-btn w-full py-1 px-2 rounded-[var(--wp-r-sm)] border border-[var(--wp-done)] bg-[var(--wp-surface)] hover:bg-[var(--wp-done)] hover:text-white text-[var(--wp-done)] text-xs wp-mono font-medium cursor-pointer"
                              >
                                Mark Interview -&gt;
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
