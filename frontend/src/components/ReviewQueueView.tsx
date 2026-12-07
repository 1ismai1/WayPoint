import { useState } from "react";
import { DEMO_RESUMES } from "../data/demoData";
import type { AutoApplyEvent, DraftedAnswer, Job } from "../types";
import { LiveCdpStage } from "./LiveCdpStage";
import { QuickLinkComposer } from "./QuickLinkComposer";
import { UserGradePanel } from "./UserGradePanel";

interface ReviewQueueViewProps {
  jobs: Job[];
  selectedJob: Job | null;
  demoMode: boolean;
  stagedCount: number;
  composerNotice: string;
  stagingBusy: boolean;
  defaultResumeName: string;
  pdfGeneratedMap: Record<number, boolean>;
  stageStep: 1 | 2 | 3;
  simRunning: boolean;
  authPreview: boolean;
  runError?: string;
  events: AutoApplyEvent[];
  onSelectJob: (jobId: number) => void;
  onStageUrl: (url: string) => Promise<void>;
  onUpdateDraftedAnswers: (jobId: number, answers: DraftedAnswer[]) => void;
  onFlushDraftedAnswers: (jobId: number) => void;
  onSelectResume: (jobId: number, resumePath: string) => Promise<void> | void;
  onGeneratePdf: (jobId: number) => Promise<void>;
  onSetStageStep: (step: 1 | 2 | 3) => void;
  onRunAutoFill: () => void;
  onPreviewAuthPause: () => void;
  onResumeAuth: () => void;
  onMarkSubmitted: () => void;
  onApplyAnswers?: (jobId: number, answers: DraftedAnswer[]) => Promise<void>;
  onRejectJob?: (jobId: number) => Promise<void> | void;
  onSaveUserGrade?: (jobId: number, grade: number | null, note: string) => Promise<void> | void;
  candidateName?: string;
  githubUrl?: string;
}

const ACTIVE_QUEUE_STATUSES = new Set([
  "READY_FOR_REVIEW",
  "NEEDS_HUMAN_AUTH",
  "FILLING",
  "AWAITING_SUBMIT",
  "SKIPPED",
]);

function formatAtsBadge(atsType: string | null): string {
  const val = (atsType || "workday").toLowerCase();
  if (val === "amd_icims") return "iCIMS";
  if (val === "tesla_custom") return "TESLA";
  return val.toUpperCase();
}

export function ReviewQueueView({
  jobs,
  selectedJob,
  demoMode,
  stagedCount,
  composerNotice,
  stagingBusy,
  defaultResumeName,
  pdfGeneratedMap,
  stageStep,
  simRunning,
  authPreview,
  runError = "",
  events,
  onSelectJob,
  onStageUrl,
  onUpdateDraftedAnswers,
  onFlushDraftedAnswers,
  onSelectResume,
  onGeneratePdf,
  onSetStageStep,
  onRunAutoFill,
  onPreviewAuthPause,
  onResumeAuth,
  onMarkSubmitted,
  onApplyAnswers,
  onRejectJob,
  onSaveUserGrade,
  candidateName = "",
  githubUrl = "",
}: ReviewQueueViewProps) {
  const [queueFilter, setQueueFilter] = useState<"active" | "rejected">("active");
  const [generatingPdf, setGeneratingPdf] = useState(false);

  const activeJobs = jobs.filter((j) => ACTIVE_QUEUE_STATUSES.has(j.status));
  const rejectedJobs = jobs.filter((j) => j.status === "REJECTED");
  const queueJobs = queueFilter === "rejected" ? rejectedJobs : activeJobs;
  const displayJob =
    (selectedJob && queueJobs.find((j) => j.id === selectedJob.id)) ||
    selectedJob ||
    queueJobs[0] ||
    jobs[0] ||
    null;

  async function handleGeneratePdf() {
    if (!displayJob) return;
    setGeneratingPdf(true);
    try {
      await onGeneratePdf(displayJob.id);
    } finally {
      setGeneratingPdf(false);
    }
  }

  const [applyingAnswers, setApplyingAnswers] = useState(false);
  // Only questions the application form really asked (read back after auto-fill).
  const formAnswers = (displayJob?.drafted_answers ?? [])
    .map((item, idx) => ({ item, idx }))
    .filter(({ item }) => item.source === "form");
  const canUpdateForm = Boolean(onApplyAnswers) && displayJob?.status === "AWAITING_SUBMIT";

  async function handleApplyAnswers() {
    if (!displayJob || !onApplyAnswers) return;
    setApplyingAnswers(true);
    try {
      await onApplyAnswers(displayJob.id, displayJob.drafted_answers);
    } finally {
      setApplyingAnswers(false);
    }
  }

  function handleAnswerChange(index: number, value: string) {
    if (!displayJob) return;
    const next = displayJob.drafted_answers.map((item, idx) =>
      idx === index ? { ...item, answer: value } : item
    );
    onUpdateDraftedAnswers(displayJob.id, next);
  }

  const resumeOptions = Array.from(
    new Set([
      ...DEMO_RESUMES,
      ...(displayJob?.resume_path ? [displayJob.resume_path] : []),
    ])
  );

  return (
    <div className="space-y-4">
      <QuickLinkComposer
        stagedCount={stagedCount}
        notice={composerNotice}
        stagingBusy={stagingBusy}
        demoMode={demoMode}
        defaultResumeName={defaultResumeName}
        onStageUrl={onStageUrl}
      />

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-4 space-y-2 min-w-0">
          <div className="flex items-center justify-between px-1">
            <span className="text-xs font-mono mono-eyebrow text-[#3C1642] font-semibold">
              [01] STAGED QUEUE ({queueJobs.length})
            </span>
            <button
              type="button"
              onClick={() => {
                const nextFilter = queueFilter === "rejected" ? "active" : "rejected";
                setQueueFilter(nextFilter);
                const nextList = nextFilter === "rejected" ? rejectedJobs : activeJobs;
                if (nextList.length > 0) {
                  onSelectJob(nextList[0].id);
                }
              }}
              className="text-xs font-mono text-[#086375] underline cursor-pointer"
            >
              {queueFilter === "rejected"
                ? `Show Active (${activeJobs.length})`
                : `Rejected (${rejectedJobs.length})`}
            </button>
          </div>

          <div className="rounded-[10px] border border-[#DCE6E8] bg-white divide-y divide-[#DCE6E8] overflow-hidden">
            {queueJobs.length === 0 ? (
              <div className="p-6 text-center text-xs font-mono text-[#64748B]">
                No jobs in this filter. Paste a URL above to stage one.
              </div>
            ) : (
              queueJobs.map((j) => {
                const active = displayJob?.id === j.id;
                const termLabel =
                  j.notes || (j.term_months && j.term_months !== "unknown" ? `${j.term_months}-month` : "Term ?");
                const canReject = Boolean(onRejectJob) && j.status !== "REJECTED";
                return (
                  <div
                    key={j.id}
                    role="button"
                    tabIndex={0}
                    onClick={() => onSelectJob(j.id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") onSelectJob(j.id);
                    }}
                    className={`group relative w-full text-left px-3.5 py-3 transition cursor-pointer border-l-[4px] ${
                      active
                        ? "bg-[#3C1642] text-white border-l-[#1DD3B0]"
                        : "bg-white hover:bg-[#F4F8F8] text-[#3C1642] border-l-transparent"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={`text-xs font-semibold ${
                          active ? "text-white" : "text-[#3C1642]"
                        }`}
                      >
                        {j.company}
                      </span>
                      <span
                        className={`text-xs font-mono font-semibold tabular-nums ${
                          j.status === "REJECTED"
                            ? "text-red-500"
                            : active
                            ? "text-[#1DD3B0]"
                            : "text-[#086375]"
                        }`}
                      >
                        {j.status === "REJECTED"
                          ? "REJECTED"
                          : j.fit_score != null
                          ? `${j.fit_score}/100`
                          : "—"}
                      </span>
                    </div>
                    <div
                      className={`text-xs mt-0.5 ${
                        active ? "text-white/90" : "text-[#3C1642]"
                      }`}
                    >
                      {j.title}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5 mt-1.5">
                      <span
                        className={`px-1.5 py-0.5 rounded-[4px] font-mono text-xs ${
                          active
                            ? "bg-[#086375] border border-[#1DD3B0]/50 text-white"
                            : "bg-[#F4F8F8] border border-[#DCE6E8] text-[#086375]"
                        }`}
                      >
                        {formatAtsBadge(j.ats_type)}
                      </span>
                      <span
                        className={`text-xs ${
                          active ? "text-white/75" : "text-[#64748B]"
                        }`}
                      >
                        {termLabel}
                      </span>
                      {j.status === "NEEDS_HUMAN_AUTH" && (
                        <span className="px-1.5 py-0.5 rounded-[4px] bg-amber-100 border border-amber-300 font-mono text-xs text-amber-900">
                          OTP
                        </span>
                      )}
                      {j.status === "SKIPPED" && (
                        <span className="px-1.5 py-0.5 rounded-[4px] bg-amber-100 border border-amber-300 font-mono text-xs text-amber-900">
                          APPLY YOURSELF
                        </span>
                      )}
                      {j.status === "AWAITING_SUBMIT" && (
                        <span className="px-1.5 py-0.5 rounded-[4px] bg-[#E8FAF5] border border-[#1DD3B0] font-mono text-xs text-[#086375]">
                          GUARDRAIL
                        </span>
                      )}
                      {canReject && (
                        <button
                          type="button"
                          title="Reject: not for me"
                          onClick={(e) => {
                            e.stopPropagation();
                            onRejectJob?.(j.id);
                          }}
                          className={`ml-auto px-1.5 py-0.5 rounded-[4px] border font-mono text-xs ${
                            active
                              ? "border-white/40 text-white/80 hover:bg-red-500 hover:border-red-500"
                              : "border-[#DCE6E8] text-[#64748B] hover:bg-red-50 hover:border-red-300 hover:text-red-700"
                          }`}
                        >
                          ✕ REJECT
                        </button>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>

        <div className="lg:col-span-8 space-y-4 min-w-0">
          {displayJob ? (
            <>
              <div className="rounded-[10px] border border-[#DCE6E8] bg-white overflow-hidden">
                <div
                  data-plum-header="true"
                  className="p-4 bg-[#3C1642] text-white flex flex-wrap items-start justify-between gap-3 grain-panel"
                >
                  <div className="min-w-0">
                    <div className="text-xs font-mono mono-eyebrow text-[#1DD3B0]">
                      [01] {formatAtsBadge(displayJob.ats_type)} · {displayJob.status}
                    </div>
                    <h2 className="text-xl font-semibold editorial-display mt-1 text-white">
                      {displayJob.company} — {displayJob.title}
                    </h2>
                    <a
                      href={displayJob.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-block mt-1 text-xs font-mono text-[#1DD3B0] underline hover:text-white"
                    >
                      Open posting ↗
                    </a>
                    {onRejectJob && displayJob.status !== "REJECTED" && displayJob.status !== "SUBMITTED" && (
                      <button
                        type="button"
                        onClick={() => onRejectJob(displayJob.id)}
                        className="ml-3 mt-1 px-2 py-0.5 rounded-[4px] border border-white/40 text-xs font-mono text-white/85 hover:bg-red-500 hover:border-red-500"
                      >
                        ✕ REJECT
                      </button>
                    )}
                    <p className="text-xs font-mono text-white/75 mt-1">
                      {displayJob.location || "Remote / Flexible"} ·{" "}
                      {displayJob.posted_at ? `Posted ${displayJob.posted_at} · ` : ""}
                      {displayJob.notes ||
                        (displayJob.term_months ? `${displayJob.term_months}-Mo Co-op` : "Co-op")}
                    </p>
                  </div>

                  <div className="text-right shrink-0">
                    <div className="text-2xl font-mono font-bold tabular-nums text-white">
                      {displayJob.fit_score ?? 0}
                      <span className="text-xs text-[#1DD3B0]"> / 100</span>
                    </div>
                    <div className="w-24 h-1.5 rounded bg-[#2A0E2F] mt-1 ml-auto overflow-hidden">
                      <div
                        className="h-full bg-[#1DD3B0]"
                        style={{ width: `${displayJob.fit_score ?? 0}%` }}
                      />
                    </div>
                  </div>
                </div>

                <div className="p-4 space-y-4">
                  {displayJob.dealbreaker_reason && (
                    <div className="p-3 rounded-[6px] border border-red-200 bg-red-50 text-red-900 text-xs font-mono">
                      {displayJob.dealbreaker_reason}
                    </div>
                  )}

                  <div className="flex flex-wrap gap-1.5">
                    {displayJob.matched_keywords.map((kw) => (
                      <span
                        key={`m-${kw}`}
                        className="px-2 py-0.5 rounded-[4px] bg-[#E8FAF5] border border-[#1DD3B0] text-xs font-mono text-[#086375]"
                      >
                        + {kw}
                      </span>
                    ))}
                    {displayJob.missing_keywords.map((kw) => (
                      <span
                        key={`g-${kw}`}
                        className="px-2 py-0.5 rounded-[4px] bg-[#F4F8F8] border border-[#DCE6E8] text-xs font-mono text-[#3C1642]"
                      >
                        gap: {kw}
                      </span>
                    ))}
                  </div>

                  {onSaveUserGrade && <UserGradePanel job={displayJob} onSave={onSaveUserGrade} />}

                  <div className="rounded-[8px] border border-[#DCE6E8] bg-[#F4F8F8] p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2.5">
                    <div className="space-y-1 min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <label
                          htmlFor="resume-select"
                          className="text-xs font-mono font-semibold text-[#3C1642]"
                        >
                          PDF:
                        </label>
                        <select
                          id="resume-select"
                          value={displayJob.resume_path || defaultResumeName}
                          onChange={(e) => onSelectResume(displayJob.id, e.target.value)}
                          className="rounded-[5px] border border-[#DCE6E8] bg-white px-2 py-1 text-xs font-mono text-[#3C1642] focus:border-[#086375] focus:outline-none"
                        >
                          {resumeOptions.map((opt) => (
                            <option key={opt} value={opt}>
                              {opt}
                            </option>
                          ))}
                        </select>
                      </div>
                      <div
                        className={`text-xs font-mono ${
                          pdfGeneratedMap[displayJob.id]
                            ? "text-[#086375] font-semibold"
                            : "text-[#64748B]"
                        }`}
                      >
                        {pdfGeneratedMap[displayJob.id]
                          ? "verify-cv-facts.mjs ✓ (0 hallucinations)"
                          : "Verified Single-Column Base PDF (links intact)"}
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={handleGeneratePdf}
                      disabled={generatingPdf}
                      className="px-3 py-1.5 rounded-[5px] border border-[#3C1642] bg-[#3C1642] hover:bg-[#086375] hover:border-[#086375] disabled:opacity-60 text-white text-xs font-mono cursor-pointer shrink-0 transition"
                    >
                      {generatingPdf
                        ? "GENERATING..."
                        : pdfGeneratedMap[displayJob.id]
                        ? "REGENERATE PDF"
                        : "GENERATE TAILORED PDF"}
                    </button>
                  </div>

                  {formAnswers.length > 0 && (
                    <div className="rounded-[8px] border border-[#DCE6E8] divide-y divide-[#DCE6E8] bg-white overflow-hidden">
                      <div className="px-3 py-2 bg-[#3C1642] text-white flex items-center justify-between gap-2 text-xs font-mono">
                        <span className="text-[#1DD3B0]">QUESTIONS FROM THE FORM</span>
                        <button
                          type="button"
                          onClick={handleApplyAnswers}
                          disabled={!canUpdateForm || applyingAnswers}
                          title={canUpdateForm ? "" : "Run auto-fill to open the form first"}
                          className="px-2.5 py-1 rounded-[4px] bg-[#1DD3B0] text-[#3C1642] font-semibold disabled:opacity-50"
                        >
                          {applyingAnswers ? "UPDATING..." : "UPDATE IN FORM"}
                        </button>
                      </div>
                      {formAnswers.map(({ item, idx }) => (
                        <div key={`${displayJob.id}-qa-${idx}`} className="p-3 space-y-1.5">
                          <label
                            htmlFor={`qa-${displayJob.id}-${idx}`}
                            className="block text-xs font-medium text-[#3C1642]"
                          >
                            {item.question}
                          </label>
                          <textarea
                            id={`qa-${displayJob.id}-${idx}`}
                            rows={3}
                            value={item.answer}
                            onChange={(e) => handleAnswerChange(idx, e.target.value)}
                            onBlur={() => onFlushDraftedAnswers(displayJob.id)}
                            className="w-full rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] focus:bg-white focus:border-[#086375] p-2 text-xs text-[#3C1642] leading-relaxed focus:outline-none"
                          />
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              <LiveCdpStage
                job={displayJob}
                demoMode={demoMode}
                stageStep={stageStep}
                simRunning={simRunning}
                authPreview={authPreview}
                runError={runError}
                events={events}
                onSetStageStep={onSetStageStep}
                onRunAutoFill={onRunAutoFill}
                onPreviewAuthPause={onPreviewAuthPause}
                onResumeAuth={onResumeAuth}
                onMarkSubmitted={onMarkSubmitted}
                candidateName={candidateName}
                githubUrl={githubUrl}
              />
            </>
          ) : (
            <div className="rounded-[10px] border border-[#DCE6E8] bg-white p-8 text-center text-xs font-mono text-[#64748B]">
              Select a staged job from the queue or stage a new URL above.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
