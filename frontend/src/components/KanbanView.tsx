import type { Job, JobStatus } from "../types";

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
  statuses: JobStatus[];
}> = [
  { key: "SCOUTED", title: "Scouted", statuses: ["SCOUTED"] },
  {
    key: "READY_FOR_REVIEW",
    title: "Ready for Review",
    statuses: ["READY_FOR_REVIEW", "FILLING", "AWAITING_SUBMIT"],
  },
  { key: "NEEDS_HUMAN_AUTH", title: "Needs You", statuses: ["NEEDS_HUMAN_AUTH", "SKIPPED"] },
  { key: "SUBMITTED", title: "Submitted", statuses: ["SUBMITTED"] },
  { key: "INTERVIEW", title: "Interview", statuses: ["INTERVIEW"] },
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
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-mono mono-eyebrow text-[#3C1642] font-semibold">
          [02] APPLICATION PIPELINE · CLICK ANY CARD TO INSPECT
        </div>
        <div className="text-xs font-mono text-[#086375]">
          {scoringPending > 0
            ? `${scoringPending} jobs waiting to be scored on the next scan`
            : "Validates SQLite state machine transitions"}
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="p-2.5 rounded-[6px] border border-red-200 bg-red-50 text-red-900 text-xs font-mono"
        >
          {errorMessage}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 xl:grid-cols-5 gap-3">
        {KANBAN_COLUMNS.map((col) => {
          const items = jobs.filter((j) => col.statuses.includes(j.status));
          return (
            <div
              key={col.key}
              data-testid={`kanban-col-${col.key}`}
              className="rounded-[10px] border border-[#DCE6E8] bg-white overflow-hidden"
            >
              <div className="px-3 py-2 bg-[#3C1642] text-white flex items-center justify-between">
                <span className="text-xs font-mono mono-eyebrow">{col.title}</span>
                <span className="px-1.5 py-0.5 rounded-[4px] bg-[#086375] border border-[#1DD3B0]/50 text-xs font-mono text-[#1DD3B0]">
                  {items.length}
                </span>
              </div>

              <div className="p-2.5 space-y-2 bg-[#F4F8F8] min-h-[160px]">
                {items.length === 0 ? (
                  <div className="text-xs font-mono text-[#64748B] py-6 text-center">Empty</div>
                ) : (
                  items.map((j) => (
                    <div
                      key={j.id}
                      className="rounded-[8px] border border-[#DCE6E8] bg-white hover:border-[#3C1642] transition overflow-hidden"
                    >
                      <button
                        type="button"
                        onClick={() => onInspectJob(j.id)}
                        className="w-full text-left p-3 cursor-pointer"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-[#3C1642]">
                            {j.company}
                          </span>
                          <span className="text-xs font-mono font-semibold text-[#086375] tabular-nums">
                            {j.fit_score != null ? `Fit ${j.fit_score}/100` : "Not scored"}
                            {j.user_fit_score != null ? ` · You ${j.user_fit_score}` : ""}
                          </span>
                        </div>
                        <div className="text-xs text-[#3C1642] mt-1">{j.title}</div>
                        <div className="flex items-center justify-between gap-1 mt-2 text-xs font-mono text-[#64748B]">
                          <span>{(j.ats_type || "workday").toUpperCase()}</span>
                          <span>
                            {j.notes || (j.term_months && j.term_months !== "unknown" ? `${j.term_months}-month` : "Term ?")}
                          </span>
                        </div>
                      </button>
                      <div className="px-3 pb-2 -mt-1">
                        <a
                          href={j.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-xs font-mono text-[#086375] underline hover:text-[#3C1642]"
                        >
                          Open posting ↗
                        </a>
                      </div>

                      {j.status === "SCOUTED" && (
                        <div className="px-3 pb-2.5 pt-1 border-t border-[#DCE6E8] bg-[#F4F8F8] flex gap-1.5">
                          <button
                            type="button"
                            onClick={() => onTransitionStatus(j.id, "READY_FOR_REVIEW")}
                            className="flex-1 py-1 px-2 rounded-[4px] bg-[#3C1642] hover:bg-[#086375] text-white text-xs font-mono cursor-pointer transition"
                          >
                            Promote -&gt; Review
                          </button>
                          {onRejectJob && (
                            <button
                              type="button"
                              onClick={() => onRejectJob(j.id)}
                              title="Reject this job"
                              aria-label={`Reject ${j.company} ${j.title}`}
                              className="px-2.5 py-1 rounded-[4px] border border-[#DCE6E8] bg-white text-[#64748B] text-xs font-mono cursor-pointer transition hover:bg-red-500 hover:border-red-500 hover:text-white"
                            >
                              ✕
                            </button>
                          )}
                        </div>
                      )}

                      {j.status === "SUBMITTED" && (
                        <div className="px-3 pb-2.5 pt-1 border-t border-[#DCE6E8] bg-[#F4F8F8]">
                          <button
                            type="button"
                            onClick={() => onTransitionStatus(j.id, "INTERVIEW")}
                            className="w-full py-1 px-2 rounded-[4px] border border-[#086375] bg-white hover:bg-[#086375] hover:text-white text-[#086375] text-xs font-mono cursor-pointer transition"
                          >
                            Mark Interview -&gt;
                          </button>
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
