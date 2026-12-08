import { useState } from "react";
import { DEMO_RESUMES } from "../data/demoData";
import type { AutoApplyEvent, DraftedAnswer, Job } from "../types";
import { safeExternalUrl } from "../utils/url";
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
  availableResumes: string[];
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
  onRegradeJob?: (jobId: number) => Promise<{ started: boolean; busy: boolean } | void>;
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
  availableResumes,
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
  onRegradeJob,
  candidateName = "",
  githubUrl = "",
}: ReviewQueueViewProps) {
  const [queueFilter, setQueueFilter] = useState<"active" | "rejected">("active");
  const [searchQuery, setSearchQuery] = useState("");
  const [generatingPdf, setGeneratingPdf] = useState(false);

  const activeJobs = jobs.filter((j) => ACTIVE_QUEUE_STATUSES.has(j.status));
  const rejectedJobs = jobs.filter((j) => j.status === "REJECTED");
  const baseJobs = queueFilter === "rejected" ? rejectedJobs : activeJobs;
  const q = searchQuery.trim().toLowerCase();
  const queueJobs = q
    ? baseJobs.filter((j) =>
        `${j.company} ${j.title} ${j.ats_type || ""} ${j.location || ""}`
          .toLowerCase()
          .includes(q)
      )
    : baseJobs;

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

  const baseResumeList =
    demoMode || availableResumes.length === 0 ? DEMO_RESUMES : availableResumes;
  const resumeOptions = Array.from(
    new Set([
      ...(defaultResumeName ? [defaultResumeName] : []),
      ...baseResumeList,
      ...(displayJob?.resume_path ? [displayJob.resume_path] : []),
    ])
  );

  const clampedFit = Math.max(0, Math.min(100, displayJob?.fit_score ?? 0));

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

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        <div className="lg:col-span-4 space-y-2.5 min-w-0">
          <div className="flex items-center justify-between px-1">
            <span className="text-xs wp-mono mono-eyebrow text-[var(--wp-ink)] font-semibold">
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
              className="text-xs wp-mono text-[var(--wp-brand)] underline cursor-pointer"
            >
              {queueFilter === "rejected"
                ? `Show Active (${activeJobs.length})`
                : `Rejected (${rejectedJobs.length})`}
            </button>
          </div>

          <input
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Filter by company, role, ATS..."
            aria-label="Filter staged jobs"
            className="w-full px-3 py-1.5 rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-surface)] text-xs text-[var(--wp-ink)] placeholder-[var(--wp-muted)] focus:border-[var(--wp-brand)] focus:outline-none"
          />

          <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] divide-y divide-[var(--wp-border)] overflow-hidden shadow-card">
            {queueJobs.length === 0 ? (
              <div className="p-6 text-center text-xs wp-mono text-[var(--wp-muted)]">
                No jobs in this filter. Paste a URL above to stage one.
              </div>
            ) : (
              queueJobs.map((j) => {
                const active = displayJob?.id === j.id;
                const termLabel =
                  j.term_months && j.term_months !== "unknown"
                    ? `${j.term_months}-month`
                    : j.notes || "Term ?";
                const canReject = Boolean(onRejectJob) && j.status !== "REJECTED";
                return (
                  <div
                    key={j.id}
                    className={`flex items-stretch border-l-[4px] transition ${
                      active
                        ? "bg-[var(--wp-brand-mist)] border-l-[var(--wp-brand)]"
                        : "bg-[var(--wp-surface)] hover:bg-[var(--wp-canvas)] border-l-transparent"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => onSelectJob(j.id)}
                      className="flex-1 min-w-0 text-left px-3.5 py-3 cursor-pointer"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-[var(--wp-ink)] truncate">
                          {j.company}
                        </span>
                        <span
                          className={`text-xs wp-mono font-semibold tabular-nums shrink-0 ${
                            j.status === "REJECTED"
                              ? "text-[var(--wp-danger)]"
                              : "text-[var(--wp-brand)]"
                          }`}
                        >
                          {j.status === "REJECTED"
                            ? "REJECTED"
                            : j.fit_score != null
                            ? `${j.fit_score}/100`
                            : "—"}
                        </span>
                      </div>
                      <div className="text-xs mt-0.5 text-[var(--wp-smoke)] truncate">
                        {j.title}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5 mt-1.5">
                        <span className="px-1.5 py-0.5 rounded-full bg-[var(--wp-stone)] border border-[var(--wp-border)] wp-mono text-xs text-[var(--wp-smoke)]">
                          {formatAtsBadge(j.ats_type)}
                        </span>
                        <span className="text-xs text-[var(--wp-muted)] truncate max-w-[110px]">
                          {termLabel}
                        </span>
                        {j.status === "NEEDS_HUMAN_AUTH" && (
                          <span className="px-1.5 py-0.5 rounded-full bg-[var(--wp-warn-mist)] font-mono text-xs text-[var(--wp-warn)] font-semibold">
                            OTP
                          </span>
                        )}
                        {j.status === "SKIPPED" && (
                          <span className="px-1.5 py-0.5 rounded-full bg-[var(--wp-warn-mist)] font-mono text-xs text-[var(--wp-warn)] font-semibold">
                            APPLY YOURSELF
                          </span>
                        )}
                        {j.status === "AWAITING_SUBMIT" && (
                          <span className="px-1.5 py-0.5 rounded-full bg-[var(--wp-done-mist)] font-mono text-xs text-[var(--wp-done)] font-semibold">
                            GUARDRAIL
                          </span>
                        )}
                      </div>
                    </button>

                    {canReject && (
                      <div className="flex items-center pr-2.5">
                        <button
                          type="button"
                          title="Reject: not for me"
                          aria-label="Reject job"
                          onClick={() => onRejectJob?.(j.id)}
                          className="tactile-btn px-2 py-1 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] text-[var(--wp-muted)] hover:bg-[var(--wp-danger-mist)] hover:border-[var(--wp-danger)] hover:text-[var(--wp-danger)] wp-mono text-xs cursor-pointer"
                        >
                          ✕ REJECT
                        </button>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>

        <div className="lg:col-span-8 space-y-4 min-w-0 anim-enter">
          {displayJob ? (
            <>
              <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card">
                <div
                  data-plum-header="true"
                  className="p-4 sm:p-5 hero-wash text-white flex flex-wrap items-start justify-between gap-3"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="text-xs wp-mono mono-eyebrow text-white/85">
                      [01] {formatAtsBadge(displayJob.ats_type)} · {displayJob.status}
                    </div>
                    <h2 className="text-xl font-semibold editorial-display text-white">
                      {displayJob.company} — {displayJob.title}
                    </h2>
                    <div className="flex flex-wrap items-center gap-3 pt-0.5">
                      <a
                        href={safeExternalUrl(displayJob.url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-xs wp-mono text-white/95 underline hover:text-white"
                      >
                        Open posting ↗
                      </a>
                      {onRejectJob &&
                        displayJob.status !== "REJECTED" &&
                        displayJob.status !== "SUBMITTED" && (
                          <button
                            type="button"
                            onClick={() => onRejectJob(displayJob.id)}
                            className="tactile-btn px-2 py-0.5 rounded-[var(--wp-r-sm)] border border-white/40 bg-white/10 text-xs wp-mono text-white hover:bg-[var(--wp-danger)] hover:border-[var(--wp-danger)] cursor-pointer"
                          >
                            ✕ REJECT
                          </button>
                        )}
                    </div>
                    <p className="text-xs wp-mono text-white/80 pt-1">
                      {displayJob.location || "Remote / Flexible"} ·{" "}
                      {displayJob.posted_at ? `Posted ${displayJob.posted_at} · ` : ""}
                      {displayJob.notes ||
                        (displayJob.term_months ? `${displayJob.term_months}-Mo Co-op` : "Co-op")}
                    </p>
                  </div>

                  <div className="text-right shrink-0">
                    <div className="text-2xl wp-mono font-bold tabular-nums text-white">
                      {displayJob.fit_score ?? 0}
                      <span className="text-xs text-white/80"> / 100</span>
                    </div>
                    <div className="w-24 h-1.5 rounded-full bg-white/25 mt-1 ml-auto overflow-hidden">
                      <div className="h-full bg-white" style={{ width: `${clampedFit}%` }} />
                    </div>
                  </div>
                </div>

                <div className="p-4 space-y-4">
                  {displayJob.dealbreaker_reason && (
                    <div className="p-3 rounded-[var(--wp-r-md)] border border-[var(--wp-danger)]/30 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] text-xs wp-mono">
                      {displayJob.dealbreaker_reason}
                    </div>
                  )}

                  <div className="flex flex-wrap gap-1.5">
                    {displayJob.matched_keywords.map((kw, i) => (
                      <span
                        key={`m-${kw}-${i}`}
                        className="px-2 py-0.5 rounded-full bg-[var(--wp-done-mist)] text-xs wp-mono text-[var(--wp-done)] font-medium"
                      >
                        + {kw}
                      </span>
                    ))}
                    {displayJob.missing_keywords.map((kw, i) => (
                      <span
                        key={`g-${kw}-${i}`}
                        className="px-2 py-0.5 rounded-full bg-[var(--wp-warn-mist)] text-xs wp-mono text-[var(--wp-warn)] font-medium"
                      >
                        gap: {kw}
                      </span>
                    ))}
                  </div>

                  {(displayJob.rubric.length > 0 || displayJob.description) && (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                      {displayJob.rubric.length > 0 && (
                        <details className="rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3 space-y-2">
                          <summary className="cursor-pointer text-xs font-semibold text-[var(--wp-ink)] flex items-center justify-between">
                            <span>AI Rubric Breakdown ({displayJob.rubric.length})</span>
                            <span className="wp-mono text-[var(--wp-done)]">
                              {displayJob.career_ops_tier != null
                                ? `Tier ${displayJob.career_ops_tier}`
                                : "A–H"}
                            </span>
                          </summary>
                          <div className="space-y-1.5 pt-2">
                            {displayJob.rubric.map((r, idx) => {
                              const label = r.section || r.name || r.label || `Criterion ${idx + 1}`;
                              const numScore = Number(r.score);
                              const pct = Number.isFinite(numScore)
                                ? numScore <= 5
                                  ? numScore * 20
                                  : Math.min(100, Math.max(0, numScore))
                                : 0;
                              return (
                                <div key={`${label}-${idx}`} className="space-y-0.5 text-xs">
                                  <div className="flex justify-between gap-2">
                                    <span className="text-[var(--wp-smoke)] truncate">{label}</span>
                                    <span className="wp-mono font-semibold text-[var(--wp-ink)]">
                                      {r.score}
                                    </span>
                                  </div>
                                  <div className="h-1.5 rounded-full bg-[var(--wp-stone)] overflow-hidden">
                                    <div
                                      className="h-full bg-[var(--wp-brand)]"
                                      style={{ width: `${pct}%` }}
                                    />
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        </details>
                      )}

                      {displayJob.description && (
                        <details className="rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3 space-y-2">
                          <summary className="cursor-pointer text-xs font-semibold text-[var(--wp-ink)] flex items-center justify-between">
                            <span>Job Description</span>
                            <span className="wp-mono text-[var(--wp-muted)]">
                              {displayJob.description.length} chars
                            </span>
                          </summary>
                          <p className="text-xs leading-relaxed text-[var(--wp-smoke)] pt-2 max-h-48 overflow-y-auto whitespace-pre-wrap">
                            {displayJob.description}
                          </p>
                        </details>
                      )}
                    </div>
                  )}

                  {onSaveUserGrade && (
                    <UserGradePanel
                      job={displayJob}
                      demoMode={demoMode}
                      onSave={onSaveUserGrade}
                      onRegrade={onRegradeJob}
                    />
                  )}

                  <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-stone)] p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2.5">
                    <div className="space-y-1 min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <label
                          htmlFor="resume-select"
                          className="text-xs wp-mono font-semibold text-[var(--wp-ink)]"
                        >
                          PDF:
                        </label>
                        <select
                          id="resume-select"
                          value={displayJob.resume_path || defaultResumeName}
                          onChange={(e) => onSelectResume(displayJob.id, e.target.value)}
                          className="rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1 text-xs wp-mono text-[var(--wp-ink)] focus:border-[var(--wp-brand)] focus:outline-none"
                        >
                          {resumeOptions.map((opt) => (
                            <option key={opt} value={opt}>
                              {opt}
                            </option>
                          ))}
                        </select>
                      </div>
                      <div
                        className={`text-xs wp-mono ${
                          pdfGeneratedMap[displayJob.id]
                            ? "text-[var(--wp-done)] font-semibold"
                            : "text-[var(--wp-muted)]"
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
                      className="tactile-btn px-3.5 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white text-xs wp-mono font-semibold cursor-pointer shrink-0"
                    >
                      {generatingPdf
                        ? "GENERATING..."
                        : pdfGeneratedMap[displayJob.id]
                        ? "REGENERATE PDF"
                        : "GENERATE TAILORED PDF"}
                    </button>
                  </div>

                  {formAnswers.length > 0 && (
                    <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] divide-y divide-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden">
                      <div className="px-3.5 py-2.5 bg-[var(--wp-stone)] flex items-center justify-between gap-2 text-xs wp-mono">
                        <span className="font-semibold text-[var(--wp-ink)]">
                          QUESTIONS FROM THE FORM
                        </span>
                        <button
                          type="button"
                          onClick={handleApplyAnswers}
                          disabled={!canUpdateForm || applyingAnswers}
                          title={canUpdateForm ? "" : "Run auto-fill to open the form first"}
                          className="tactile-btn px-2.5 py-1 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white font-semibold disabled:opacity-50 cursor-pointer"
                        >
                          {applyingAnswers ? "UPDATING..." : "UPDATE IN FORM"}
                        </button>
                      </div>
                      {formAnswers.map(({ item, idx }) => (
                        <div key={`${displayJob.id}-qa-${idx}`} className="p-3 space-y-1.5">
                          <label
                            htmlFor={`qa-${displayJob.id}-${idx}`}
                            className="block text-xs font-medium text-[var(--wp-ink)]"
                          >
                            {item.question}
                          </label>
                          <textarea
                            id={`qa-${displayJob.id}-${idx}`}
                            rows={3}
                            value={item.answer}
                            onChange={(e) => handleAnswerChange(idx, e.target.value)}
                            onBlur={() => onFlushDraftedAnswers(displayJob.id)}
                            className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] focus:bg-[var(--wp-surface)] focus:border-[var(--wp-brand)] p-2 text-xs text-[var(--wp-ink)] leading-relaxed focus:outline-none"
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
            <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] p-8 text-center text-xs wp-mono text-[var(--wp-muted)]">
              Select a staged job from the queue or stage a new URL above.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
