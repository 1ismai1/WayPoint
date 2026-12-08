import type { Job, JobStatus } from "../types";
import { atsName } from "../utils/labels";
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
    title: "Ready for review",
    accentVar: "var(--wp-brand)",
    statuses: ["READY_FOR_REVIEW", "FILLING", "AWAITING_SUBMIT"],
  },
  {
    key: "NEEDS_HUMAN_AUTH",
    title: "Needs you",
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
      <p className="text-sm text-[var(--wp-muted)] px-1">
        Click a card to open it.
        {scoringPending > 0 ? ` ${scoringPending} jobs will be scored on the next scan.` : ""}
      </p>

      {errorMessage && (
        <div
          role="alert"
          className="p-2.5 rounded-[var(--wp-r-md)] bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] text-sm"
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
                className="rounded-[var(--wp-r-lg)] bg-[var(--wp-stone)] flex flex-col"
              >
                <div className="px-3.5 pt-3 pb-2 flex items-center gap-2">
                  <span
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: col.accentVar }}
                    aria-hidden="true"
                  />
                  <span className="text-sm font-semibold text-[var(--wp-ink)]">{col.title}</span>
                  <span className="text-sm text-[var(--wp-muted)] tabular-nums">{items.length}</span>
                </div>

                <div className="p-2 pt-0 space-y-2 min-h-[180px] flex-1">
                  {items.length === 0 ? (
                    <div className="text-xs text-[var(--wp-muted)] py-8 text-center">Nothing here</div>
                  ) : (
                    items.map((j) => {
                      const termText =
                        j.term_months && j.term_months !== "unknown"
                          ? `${j.term_months}-month`
                          : "Term ?";
                      return (
                        <div
                          key={j.id}
                          className="rounded-[var(--wp-r-md)] border border-transparent bg-[var(--wp-surface)] hover:border-[var(--wp-brand)] transition overflow-hidden"
                        >
                          <button
                            type="button"
                            onClick={() => onInspectJob(j.id)}
                            className="w-full text-left p-3 cursor-pointer"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-sm font-semibold text-[var(--wp-ink)] truncate">
                                {j.company}
                              </span>
                              <span
                                className="text-sm font-semibold text-[var(--wp-ink)] tabular-nums shrink-0"
                                title="Fit score (AI) · your grade"
                              >
                                {j.fit_score != null ? j.fit_score : "—"}
                                {j.user_fit_score != null ? (
                                  <span className="text-[var(--wp-muted)] font-normal"> · you {j.user_fit_score}</span>
                                ) : null}
                              </span>
                            </div>
                            <div className="text-xs text-[var(--wp-smoke)] mt-1 line-clamp-2">
                              {j.title}
                            </div>
                          </button>

                          <div className="px-3 pb-2.5 -mt-1.5 flex items-center justify-between gap-2 text-xs text-[var(--wp-muted)]">
                            <span className="truncate">
                              {atsName(j.ats_type)} · {termText}
                            </span>
                            <a
                              href={safeExternalUrl(j.url)}
                              target="_blank"
                              rel="noopener noreferrer"
                              aria-label={`Open ${j.company} posting`}
                              title="Open posting"
                              className="text-[var(--wp-muted)] hover:text-[var(--wp-brand)] shrink-0"
                            >
                              ↗
                            </a>
                          </div>

                          {j.status === "SCOUTED" && (
                            <div className="px-3 pb-3 flex gap-1.5">
                              <button
                                type="button"
                                onClick={() => onTransitionStatus(j.id, "READY_FOR_REVIEW")}
                                className="tactile-btn flex-1 py-1.5 px-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand-mist)] hover:bg-[var(--wp-brand)] text-[var(--wp-brand)] hover:text-white text-xs font-semibold cursor-pointer"
                              >
                                Move to review
                              </button>
                              {onRejectJob && (
                                <button
                                  type="button"
                                  onClick={() => onRejectJob(j.id)}
                                  title="Reject this job"
                                  aria-label={`Reject ${j.company} ${j.title}`}
                                  className="tactile-btn px-2.5 py-1.5 rounded-[var(--wp-r-sm)] text-[var(--wp-muted)] text-xs cursor-pointer hover:bg-[var(--wp-danger-mist)] hover:text-[var(--wp-danger)]"
                                >
                                  ✕
                                </button>
                              )}
                            </div>
                          )}

                          {j.status === "SUBMITTED" && (
                            <div className="px-3 pb-3">
                              <button
                                type="button"
                                onClick={() => onTransitionStatus(j.id, "INTERVIEW")}
                                className="tactile-btn w-full py-1.5 px-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-done-mist)] hover:bg-[var(--wp-done)] hover:text-white text-[var(--wp-done)] text-xs font-semibold cursor-pointer"
                              >
                                Got an interview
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
