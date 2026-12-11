import { useState, type ReactNode } from "react";
import { apiClient } from "../api/client";
import type { AutoApplyEvent, Job } from "../types";
import { atsName } from "../utils/labels";
import { safeExternalUrl } from "../utils/url";

interface LiveCdpStageProps {
  job: Job;
  demoMode: boolean;
  stageStep: 1 | 2 | 3;
  simRunning: boolean;
  authPreview: boolean;
  runError?: string;
  events: AutoApplyEvent[];
  onSetStageStep: (step: 1 | 2 | 3) => void;
  onRunAutoFill: () => void;
  onPreviewAuthPause: () => void;
  onResumeAuth: () => void;
  onMarkSubmitted: () => void;
  candidateName?: string;
  githubUrl?: string;
}

const STEP_ITEMS: Array<{ n: 1 | 2 | 3; title: string; desc: string }> = [
  {
    n: 1,
    title: "Fill the standard fields",
    desc: "Your own Chrome fills name, contact, education and uploads your resume in a couple of seconds, no AI needed.",
  },
  {
    n: 2,
    title: "Answer the custom questions",
    desc: "A local AI model picks answers for the questions the rules don't know, checked against the form's options.",
  },
  {
    n: 3,
    title: "Stop before Submit",
    desc: "WayPoint never presses Submit. It stops on the last page so you can check everything and submit yourself.",
  },
];

export function LiveCdpStage({
  job,
  demoMode,
  stageStep,
  simRunning,
  authPreview,
  runError = "",
  events,
  onSetStageStep,
  onRunAutoFill,
  onPreviewAuthPause,
  onResumeAuth,
  onMarkSubmitted,
  candidateName = "",
  githubUrl = "",
}: LiveCdpStageProps) {
  const [reportOpen, setReportOpen] = useState(false);
  const [reportNote, setReportNote] = useState("");
  const [reportMsg, setReportMsg] = useState("");
  const [reporting, setReporting] = useState(false);
  const sendReport = async () => {
    setReporting(true);
    setReportMsg("");
    try {
      const res = await apiClient.reportFailure(job.id, reportNote);
      setReportMsg(`Saved to failure_reports/${res.folder}`);
      setReportOpen(false);
      setReportNote("");
    } catch (err) {
      setReportMsg(err instanceof Error ? err.message : "Couldn't save the report");
    } finally {
      setReporting(false);
    }
  };
  const isAuth = authPreview || job.status === "NEEDS_HUMAN_AUTH";
  const cleanDomain = job.url.replace(/^https?:\/\//, "").slice(0, 60);
  const resumeLabel = job.resume_path || "Resume.pdf";
  const atsLabel = atsName(job.ats_type);
  const jobEvents = events.filter((ev) => ev.job_id === job.id).slice(-5);
  const filledByWaypoint = job.status === "AWAITING_SUBMIT";
  const safeUrl = safeExternalUrl(job.url);

  const openPostingLink = (
    <a
      href={safeUrl}
      target="_blank"
      rel="noopener noreferrer"
      className="tactile-btn inline-block px-3 py-1.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-transparent text-[var(--wp-ink)] text-sm hover:border-[var(--wp-brand)]"
    >
      Open posting ↗
    </a>
  );

  let statusPanel: ReactNode = null;
  if (!demoMode && !isAuth && !simRunning && job.status !== "FILLING") {
    const panels: Record<string, { title: string; tone: string; body: string }> = {
      SKIPPED: {
        title: "Skipped: not auto-filled",
        tone: "border-[var(--wp-warn)]/40 bg-[var(--wp-warn-mist)] text-[var(--wp-ink)]",
        body:
          job.dealbreaker_reason ||
          "WayPoint can't fill this one. Open the posting and apply there yourself.",
      },
      REJECTED: {
        title: "Rejected by the grader",
        tone: "border-[var(--wp-danger)]/35 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)]",
        body: job.dealbreaker_reason || "Scored below the bar. You can still apply yourself.",
      },
      SUBMITTED: {
        title: "Submitted ✓",
        tone: "border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-done)]",
        body: "Marked as applied.",
      },
      INTERVIEW: {
        title: "Interview ✓",
        tone: "border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-done)]",
        body: "In the interview stage.",
      },
      AWAITING_SUBMIT: {
        title: "Filled. Your turn",
        tone: "border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-ink)]",
        body:
          "Check every field in the Chrome window (WayPoint can miss or mis-fill fields), " +
          "submit there yourself, then click Mark Submitted. Page still empty or you moved " +
          "to a new step? Click Continue Filling.",
      },
    };
    const p = panels[job.status] || {
      title: "Not started yet",
      tone: "border-[var(--wp-border)] bg-[var(--wp-canvas)] text-[var(--wp-ink)]",
      body: "Click Run Auto-Fill to open this job in Chrome and fill the form.",
    };
    statusPanel = (
      <div className="p-3.5">
        <div className={`p-3.5 rounded-[var(--wp-r-md)] border space-y-2 ${p.tone}`}>
          <div className="text-sm font-semibold">{p.title}</div>
          <p className="text-sm leading-relaxed">{p.body}</p>
          <div className="flex flex-wrap gap-2">{openPostingLink}</div>
        </div>
      </div>
    );
  }

  if (!demoMode) {
    return (
      <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card">
        <div className="px-4 sm:px-5 pt-4 pb-1 flex flex-wrap items-center justify-between gap-2">
          <h3 className="wp-section-title">Auto-fill</h3>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onRunAutoFill}
              disabled={simRunning}
              className="tactile-btn px-3.5 py-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white text-sm font-semibold cursor-pointer"
            >
              {simRunning ? "Running…" : "Run auto-fill"}
            </button>
            {(job.status === "AWAITING_SUBMIT" || job.status === "NEEDS_HUMAN_AUTH") && (
              <button
                type="button"
                onClick={onResumeAuth}
                disabled={simRunning}
                title="Keep filling the page that's open in Chrome now (e.g. after you signed in)"
                className="tactile-btn px-3.5 py-2 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] text-[var(--wp-ink)] hover:border-[var(--wp-brand)] disabled:opacity-60 text-sm font-medium cursor-pointer"
              >
                Continue filling
              </button>
            )}
            <button
              type="button"
              onClick={onMarkSubmitted}
              className="tactile-btn px-3.5 py-2 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] text-[var(--wp-ink)] hover:border-[var(--wp-done)] hover:text-[var(--wp-done)] font-medium text-sm cursor-pointer"
            >
              {filledByWaypoint ? "Mark submitted" : "I applied myself"}
            </button>
            <button
              type="button"
              onClick={() => setReportOpen((v) => !v)}
              title="Something went wrong? Save a screenshot, the page and the trace for fixing"
              className="tactile-btn px-2.5 py-2 rounded-[var(--wp-r-sm)] text-[var(--wp-muted)] hover:text-[var(--wp-danger)] text-xs font-medium cursor-pointer"
            >
              Report failure
            </button>
          </div>
        </div>
        {reportOpen && (
          <div className="px-4 sm:px-5 pt-2 flex flex-wrap items-center gap-2">
            <input
              type="text"
              value={reportNote}
              onChange={(e) => setReportNote(e.target.value)}
              placeholder="What went wrong? (optional)"
              className="flex-1 min-w-[14rem] px-3 py-1.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-transparent text-sm text-[var(--wp-ink)]"
            />
            <button
              type="button"
              onClick={sendReport}
              disabled={reporting}
              className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-danger)] disabled:opacity-60 text-white text-sm font-medium cursor-pointer"
            >
              {reporting ? "Saving…" : "Save report"}
            </button>
          </div>
        )}
        {reportMsg && (
          <p className="px-4 sm:px-5 pt-1 text-xs text-[var(--wp-muted)]">{reportMsg}</p>
        )}

        {runError && !simRunning && (
          <div className="m-3.5 mb-0 p-3 rounded-[var(--wp-r-md)] bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] text-sm space-y-2">
            <div className="font-semibold">{runError.startsWith("Auto-fill stopped") ? "Auto-fill stopped" : "Couldn't start"}</div>
            <p className="leading-relaxed">{runError}</p>
            <button
              type="button"
              onClick={onRunAutoFill}
              className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] text-white font-medium cursor-pointer"
            >
              Try again
            </button>
          </div>
        )}

        {isAuth ? (
          <div className="p-3.5">
            <div className="p-3.5 rounded-[var(--wp-r-md)] border border-[var(--wp-warn)]/40 bg-[var(--wp-warn-mist)] text-[var(--wp-ink)] space-y-2">
              <div className="text-sm font-semibold text-[var(--wp-warn)]">
                Your turn in Chrome
              </div>
              <p className="text-sm leading-relaxed text-[var(--wp-smoke)]">
                Sign in, enter the code, or click Apply until the form shows, then resume.
              </p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={onResumeAuth}
                  className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white text-sm font-semibold cursor-pointer"
                >
                  Resume
                </button>
                {openPostingLink}
              </div>
            </div>
          </div>
        ) : statusPanel ? (
          statusPanel
        ) : (
          <div className="p-3.5 px-4 sm:px-5 text-sm text-[var(--wp-brand)] flex items-center gap-2">
            <span className="w-2 h-2 rounded-full bg-[var(--wp-brand)] live-dot" />
            Filling the form in Chrome…
          </div>
        )}

        {jobEvents.length > 0 && (
          <div className="m-3.5 mt-0 rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3 space-y-1.5 text-xs wp-mono">
            <div className="text-[var(--wp-muted)] font-semibold">
              Live trace
            </div>
            {jobEvents.map((ev, idx) => (
              <div key={`${ev.timestamp}-${idx}`} className="flex items-start gap-2">
                <span className="text-[var(--wp-brand)] font-semibold shrink-0">
                  [{ev.stage}]
                </span>
                <span className="text-[var(--wp-ink)] break-words">{ev.message}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card">
      <div className="px-4 sm:px-5 py-3.5 border-b border-[var(--wp-border)] flex flex-wrap items-center justify-between gap-2">
        <h3 className="wp-section-title">Auto-fill</h3>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onRunAutoFill}
            disabled={simRunning}
            className="tactile-btn px-3.5 py-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white text-sm font-semibold cursor-pointer"
          >
            {simRunning ? "Running…" : "Run auto-fill"}
          </button>
          <button
            type="button"
            onClick={onPreviewAuthPause}
            className="tactile-btn px-3 py-2 rounded-[var(--wp-r-sm)] text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] text-sm cursor-pointer"
          >
            Preview sign-in pause
          </button>
          <button
            type="button"
            onClick={onMarkSubmitted}
            className="tactile-btn px-3.5 py-2 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] text-[var(--wp-ink)] hover:border-[var(--wp-done)] hover:text-[var(--wp-done)] font-medium text-sm cursor-pointer"
          >
            Mark submitted
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12">
        <div className="xl:col-span-5 p-3 space-y-1 border-b xl:border-b-0 xl:border-r border-[var(--wp-border)] bg-[var(--wp-surface)]">
          {STEP_ITEMS.map((sb) => {
            const active = !isAuth && stageStep === sb.n;
            return (
              <button
                key={sb.n}
                type="button"
                onClick={() => onSetStageStep(sb.n)}
                className={`tactile-btn w-full text-left px-3 py-2.5 rounded-[var(--wp-r-md)] cursor-pointer ${
                  active ? "bg-[var(--wp-canvas)]" : "bg-transparent hover:bg-[var(--wp-canvas)]"
                }`}
              >
                <div className="flex items-center gap-2.5">
                  <span
                    className={`w-5 h-5 rounded-full text-[11px] font-semibold flex items-center justify-center shrink-0 ${
                      active
                        ? "bg-[var(--wp-brand)] text-white"
                        : "bg-[var(--wp-stone)] text-[var(--wp-muted)]"
                    }`}
                  >
                    {sb.n}
                  </span>
                  <span
                    className={`text-sm ${
                      active ? "font-semibold text-[var(--wp-ink)]" : "text-[var(--wp-smoke)]"
                    }`}
                  >
                    {sb.title}
                  </span>
                </div>
                {active && (
                  <p className="text-xs text-[var(--wp-smoke)] mt-1.5 pl-[30px] leading-relaxed">
                    {sb.desc}
                  </p>
                )}
              </button>
            );
          })}
        </div>

        <div className="xl:col-span-7 p-4 hero-wash space-y-3">
          <div className="rounded-[var(--wp-r-lg)] border border-[#E0D9D0] bg-white text-[#211A16] shadow-lg overflow-hidden">
            <div className="px-3 py-2 border-b border-[#E0D9D0] bg-[#FAF7F2] flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 shrink-0">
                <span className="w-2.5 h-2.5 rounded-full bg-[#211A16]/25" />
                <span className="w-2.5 h-2.5 rounded-full bg-[var(--wp-brand)] opacity-60" />
                <span className="w-2.5 h-2.5 rounded-full bg-[#14635C]" />
              </div>
              <div className="px-2 py-0.5 rounded bg-white border border-[#E0D9D0] text-xs wp-mono text-[#5D534B] truncate flex-1 min-w-0">
                {cleanDomain}
              </div>
              <span className="text-xs text-[#14635C] font-medium shrink-0 flex items-center gap-1">
                <span className="w-1.5 h-1.5 rounded-full bg-[#14635C]" />
                Your Chrome
              </span>
            </div>

            {isAuth ? (
              <div className="p-3.5 space-y-3">
                <div className="p-3 rounded-[var(--wp-r-md)] bg-[#FCF2E1] text-[#211A16] space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-[#9A5F10]">Sign-in needed</span>
                    <span className="text-xs text-[#7E7368]">Paused</span>
                  </div>
                  <p className="text-xs leading-relaxed text-[#5D534B]">
                    {job.company} ({atsLabel}) asked for a sign-in or an email code. Sign in in the
                    open Chrome tab, then resume and WayPoint picks up where it stopped.
                  </p>
                  <button
                    type="button"
                    onClick={onResumeAuth}
                    className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] text-white text-xs font-semibold cursor-pointer hover:bg-[var(--wp-brand-deep)]"
                  >
                    Resume after sign-in
                  </button>
                </div>
              </div>
            ) : stageStep === 1 ? (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-[#6E5BF0] font-semibold">Step 1 of 4 · My information</span>
                  <span className="text-[#14635C] font-medium">Filled in 1.7s</span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div className="p-2 rounded-[var(--wp-r-sm)] border border-[#E0D9D0] bg-[#FAF7F2]">
                    <div className="text-xs text-[#7E7368]">Legal name</div>
                    <div className="font-semibold text-[#211A16]">
                      {candidateName || "Candidate (set in Profile)"}
                    </div>
                  </div>
                  <div className="p-2 rounded-[var(--wp-r-sm)] border border-[#E0D9D0] bg-white">
                    <div className="text-xs text-[#7E7368]">GitHub</div>
                    <div className="text-[#211A16] truncate">
                      {githubUrl.replace(/^https?:\/\//, "") || "—"}
                    </div>
                  </div>
                </div>
                <div className="p-2 rounded-[var(--wp-r-sm)] bg-[#E6F3F1] flex items-center justify-between gap-2">
                  <span className="text-[#14635C] truncate">Resume: {resumeLabel}</span>
                  <span className="text-[#14635C] font-semibold shrink-0">Uploaded ✓</span>
                </div>
              </div>
            ) : stageStep === 2 ? (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-[#6E5BF0] font-semibold">Step 3 of 4 · Screening questions</span>
                  <span className="text-[#6E5BF0] font-medium">Answered by qwen3:8b</span>
                </div>
                <div className="p-2.5 rounded-[var(--wp-r-sm)] border border-[#E0D9D0] bg-[#FAF7F2] space-y-1">
                  <div className="text-[#211A16] leading-relaxed">
                    {(job.drafted_answers[0] && job.drafted_answers[0].answer) ||
                      "Answered the screening questions from your profile."}
                  </div>
                </div>
              </div>
            ) : (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-[#6E5BF0] font-semibold">Final page · review before submit</span>
                  <span className="text-[#14635C] font-medium">6 of 6 checked</span>
                </div>
                <div className="rounded-[var(--wp-r-sm)] border border-[#E0D9D0] divide-y divide-[#E0D9D0] bg-white">
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#5D534B]">Contact and links</span>
                    <span className="text-[#14635C] font-semibold">✓</span>
                  </div>
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#5D534B]">Resume</span>
                    <span className="text-[#14635C] font-semibold">✓</span>
                  </div>
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#5D534B]">Screening questions</span>
                    <span className="text-[#14635C] font-semibold">✓</span>
                  </div>
                </div>
                <div className="p-2.5 rounded-[var(--wp-r-sm)] bg-[#EFEBFF] text-[#211A16] flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[#6E5BF0] font-semibold">Submit is yours to press</span>
                  <span className="text-xs text-[#5D534B]">
                    Check it in Chrome, then click Mark submitted
                  </span>
                </div>
              </div>
            )}
          </div>

          {jobEvents.length > 0 && (
            <div className="rounded-[var(--wp-r-md)] border border-white/25 bg-[#211A16]/85 p-2.5 space-y-1 text-xs wp-mono text-white">
              <div className="text-white/75 font-semibold">Live trace</div>
              {jobEvents.map((ev, idx) => (
                <div key={`${ev.timestamp}-${idx}`} className="flex items-start gap-2 text-white/95">
                  <span className="text-[#D8B4FE] shrink-0">[{ev.stage}]</span>
                  <span className="break-words">{ev.message}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
