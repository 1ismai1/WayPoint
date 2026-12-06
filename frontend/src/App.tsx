import { useEffect, useRef, useState } from "react";
import { apiClient } from "./api/client";
import { KanbanView } from "./components/KanbanView";
import { ProfileMemoryModal } from "./components/ProfileMemoryModal";
import { ReviewQueueView } from "./components/ReviewQueueView";
import { ScoutRulesView } from "./components/ScoutRulesView";
import { Sidebar } from "./components/Sidebar";
import { TopBar } from "./components/TopBar";
import {
  buildDemoStagedJob,
  INITIAL_DEMO_CREDENTIALS,
  INITIAL_DEMO_DAEMON_STATUS,
  INITIAL_DEMO_JOBS,
  INITIAL_DEMO_LEARNED_ANSWERS,
  INITIAL_DEMO_PROFILE,
} from "./data/demoData";
import type {
  AutoApplyEvent,
  CandidateProfile,
  CredentialStatus,
  CredentialsUpsertRequest,
  DaemonStatus,
  DraftedAnswer,
  Job,
  JobStatus,
  LearnedAnswer,
  LearnedAnswerCreateRequest,
  WorkspaceView,
} from "./types";

const ACTIVE_STAGED_STATUSES = new Set<JobStatus>([
  "READY_FOR_REVIEW",
  "NEEDS_HUMAN_AUTH",
  "FILLING",
  "AWAITING_SUBMIT",
]);

function cloneDemoJobs(): Job[] {
  return JSON.parse(JSON.stringify(INITIAL_DEMO_JOBS)) as Job[];
}

export function App() {
  const [activeView, setActiveView] = useState<WorkspaceView>("queue");
  const [demoMode, setDemoMode] = useState(false);
  const [backendReachable, setBackendReachable] = useState(false);

  const [jobs, setJobs] = useState<Job[]>(cloneDemoJobs);
  const [selectedJobId, setSelectedJobId] = useState<number>(INITIAL_DEMO_JOBS[0].id);
  const [profile, setProfile] = useState<CandidateProfile>(INITIAL_DEMO_PROFILE);
  const [credentials, setCredentials] = useState<CredentialStatus[]>(INITIAL_DEMO_CREDENTIALS);
  const [learnedAnswers, setLearnedAnswers] = useState<LearnedAnswer[]>(
    INITIAL_DEMO_LEARNED_ANSWERS
  );
  const [daemonStatus, setDaemonStatus] = useState<DaemonStatus>(INITIAL_DEMO_DAEMON_STATUS);

  const [composerNotice, setComposerNotice] = useState("");
  const [stagingBusy, setStagingBusy] = useState(false);
  const [pdfGeneratedMap, setPdfGeneratedMap] = useState<Record<number, boolean>>({});
  const [stageStep, setStageStep] = useState<1 | 2 | 3>(1);
  const [simRunning, setSimRunning] = useState(false);
  const [authPreview, setAuthPreview] = useState(false);
  const [vramGb, setVramGb] = useState("0.0");
  const [events, setEvents] = useState<AutoApplyEvent[]>([]);
  const [profileModalOpen, setProfileModalOpen] = useState(false);
  const [scanBusy, setScanBusy] = useState(false);
  const [scanNotice, setScanNotice] = useState("");

  const timersRef = useRef<number[]>([]);
  const nextDemoIdRef = useRef<number>(2000);

  function clearTimers() {
    for (const id of timersRef.current) {
      window.clearTimeout(id);
    }
    timersRef.current = [];
  }

  useEffect(() => {
    return () => clearTimers();
  }, []);

  async function loadLiveWorkspace() {
    try {
      const [liveJobs, liveProfile, liveCreds, liveAnswers, liveDaemon] = await Promise.all([
        apiClient.fetchJobs(),
        apiClient.fetchProfile(),
        apiClient.fetchCredentials(),
        apiClient.fetchLearnedAnswers(),
        apiClient.fetchDaemonStatus(),
      ]);
      setJobs(liveJobs);
      if (liveJobs.length > 0) {
        const firstActive = liveJobs.find((j) => ACTIVE_STAGED_STATUSES.has(j.status));
        setSelectedJobId((firstActive || liveJobs[0]).id);
      }
      setProfile(liveProfile);
      setCredentials(liveCreds);
      setLearnedAnswers(liveAnswers);
      setDaemonStatus(liveDaemon);
      setBackendReachable(true);
      setDemoMode(false);
    } catch {
      setBackendReachable(false);
      setDemoMode(true);
      setJobs(cloneDemoJobs());
      setSelectedJobId(INITIAL_DEMO_JOBS[0].id);
      setProfile(INITIAL_DEMO_PROFILE);
      setCredentials(INITIAL_DEMO_CREDENTIALS);
      setLearnedAnswers(INITIAL_DEMO_LEARNED_ANSWERS);
      setDaemonStatus(INITIAL_DEMO_DAEMON_STATUS);
    }
  }

  useEffect(() => {
    void loadLiveWorkspace();
  }, []);

  useEffect(() => {
    if (demoMode || !backendReachable) return undefined;

    const unsubscribe = apiClient.subscribeAutoApplyEvents((ev) => {
      setEvents((prev) => [...prev.slice(-49), ev]);

      if (ev.stage === "tier1_start" || ev.stage === "tier1_done") {
        setStageStep(1);
        setAuthPreview(false);
        setSimRunning(true);
        setVramGb("0.4");
      } else if (ev.stage === "cdp_handoff" || ev.stage === "tier2_start") {
        setStageStep(2);
        setAuthPreview(false);
        setSimRunning(true);
        setVramGb("5.8");
      } else if (ev.stage === "guardrail_triggered" || ev.stage === "awaiting_submit") {
        setStageStep(3);
        setAuthPreview(false);
        setSimRunning(false);
        setVramGb("3.2");
      } else if (ev.stage === "auth_paused") {
        setAuthPreview(true);
        setSimRunning(false);
        setVramGb("0.0");
      } else if (ev.stage === "error") {
        setSimRunning(false);
        setVramGb("0.0");
      }

      if (ev.status) {
        setJobs((prev) =>
          prev.map((j) => (j.id === ev.job_id ? { ...j, status: ev.status as JobStatus } : j))
        );
      }
    });

    return unsubscribe;
  }, [demoMode, backendReachable]);

  const stagedCount = jobs.filter((j) => ACTIVE_STAGED_STATUSES.has(j.status)).length;
  const selectedJob = jobs.find((j) => j.id === selectedJobId) || jobs[0] || null;

  function handleToggleDemoMode() {
    clearTimers();
    setSimRunning(false);
    setAuthPreview(false);
    setStageStep(1);
    setVramGb("0.0");

    if (demoMode) {
      void loadLiveWorkspace();
    } else {
      setDemoMode(true);
      setJobs(cloneDemoJobs());
      setSelectedJobId(INITIAL_DEMO_JOBS[0].id);
      setComposerNotice("Portfolio Demo Mode active (sanitized local dataset)");
    }
  }

  async function handleStageUrl(rawUrl: string) {
    setStagingBusy(true);
    try {
      if (demoMode) {
        const nextId = ++nextDemoIdRef.current;
        const staged = buildDemoStagedJob(rawUrl, nextId);
        setJobs((prev) => [staged, ...prev]);
        setSelectedJobId(staged.id);
        setComposerNotice(`Staged ${staged.company} -> Fit ${staged.fit_score}/100 via Qwen4`);
        setStageStep(1);
        setAuthPreview(false);
        return;
      }

      const created = await apiClient.stageJobUrl({
        url: rawUrl,
        source: "manual",
        promote_to_ready: true,
      });
      setJobs((prev) => [created, ...prev.filter((j) => j.id !== created.id)]);
      setSelectedJobId(created.id);
      setComposerNotice(
        created.deduplicated
          ? `Already tracked: ${created.company} (${created.status})`
          : `Staged ${created.company} -> Fit ${created.fit_score ?? 0}/100`
      );
      setStageStep(1);
      setAuthPreview(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to stage URL";
      setComposerNotice(msg);
    } finally {
      setStagingBusy(false);
    }
  }

  function runDemoAutoFillSequence(job: Job, forceAuth: boolean) {
    clearTimers();
    const isAuth = forceAuth || job.status === "NEEDS_HUMAN_AUTH";
    setSimRunning(true);
    setAuthPreview(false);
    setStageStep(1);
    setVramGb("11.4");
    setEvents((prev) => [
      ...prev.slice(-30),
      {
        job_id: job.id,
        stage: "tier1_start",
        status: "FILLING",
        message: `Tier 1 Playwright fast-fill started for ${job.company}`,
        timestamp: new Date().toISOString(),
        data: {},
      },
    ]);

    if (isAuth) {
      const tAuth = window.setTimeout(() => {
        setSimRunning(false);
        setAuthPreview(true);
        setVramGb("0.0");
        setJobs((prev) =>
          prev.map((item) =>
            item.id === job.id ? { ...item, status: "NEEDS_HUMAN_AUTH" } : item
          )
        );
      }, 850);
      timersRef.current.push(tAuth);
      return;
    }

    const t2 = window.setTimeout(() => {
      setStageStep(2);
      setEvents((prev) => [
        ...prev.slice(-30),
        {
          job_id: job.id,
          stage: "cdp_handoff",
          status: "FILLING",
          message: "Playwright disconnected -> CDP :9222 -> browser-use (qwen3:8b)",
          timestamp: new Date().toISOString(),
          data: {},
        },
      ]);
    }, 900);

    const t3 = window.setTimeout(() => {
      setStageStep(3);
      setSimRunning(false);
      setVramGb("3.2");
      setJobs((prev) =>
        prev.map((item) =>
          item.id === job.id ? { ...item, status: "AWAITING_SUBMIT" } : item
        )
      );
      setEvents((prev) => [
        ...prev.slice(-30),
        {
          job_id: job.id,
          stage: "guardrail_triggered",
          status: "AWAITING_SUBMIT",
          message: "Hard Submit Guardrail halted execution before final submit",
          timestamp: new Date().toISOString(),
          data: {},
        },
      ]);
    }, 1900);

    timersRef.current.push(t2, t3);
  }

  async function handleRunAutoFill() {
    if (!selectedJob) return;
    if (demoMode) {
      runDemoAutoFillSequence(selectedJob, false);
      return;
    }

    setSimRunning(true);
    setAuthPreview(false);
    setStageStep(1);
    setVramGb("5.8");
    try {
      const updated = await apiClient.startAutoApply(selectedJob.id);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      if (updated.status === "NEEDS_HUMAN_AUTH") {
        setAuthPreview(true);
      } else if (updated.status === "AWAITING_SUBMIT") {
        setStageStep(3);
      }
    } catch (err) {
      setComposerNotice(err instanceof Error ? err.message : "Auto-apply error");
    } finally {
      setSimRunning(false);
      setVramGb("0.0");
    }
  }

  function handlePreviewAuthPause() {
    if (!selectedJob) return;
    runDemoAutoFillSequence(selectedJob, true);
  }

  async function handleResumeAuth() {
    if (!selectedJob) return;
    if (demoMode) {
      const resumed: Job = { ...selectedJob, status: "READY_FOR_REVIEW" };
      setJobs((prev) => prev.map((j) => (j.id === resumed.id ? resumed : j)));
      setAuthPreview(false);
      runDemoAutoFillSequence(resumed, false);
      return;
    }

    setSimRunning(true);
    try {
      const updated = await apiClient.resumeAutoApply(selectedJob.id);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      setAuthPreview(false);
      if (updated.status === "AWAITING_SUBMIT") setStageStep(3);
    } finally {
      setSimRunning(false);
    }
  }

  async function handleMarkSubmitted() {
    if (!selectedJob) return;
    clearTimers();
    setSimRunning(false);
    setAuthPreview(false);
    setVramGb("0.0");

    if (demoMode) {
      const nextJobs = jobs.map((j) =>
        j.id === selectedJob.id ? { ...j, status: "SUBMITTED" as JobStatus } : j
      );
      setJobs(nextJobs);
      const nextRemaining = nextJobs.find(
        (j) => j.id !== selectedJob.id && ACTIVE_STAGED_STATUSES.has(j.status)
      );
      if (nextRemaining) setSelectedJobId(nextRemaining.id);
      setStageStep(1);
      return;
    }

    try {
      const resp = await apiClient.markJobSubmitted(selectedJob.id);
      setJobs((prev) => prev.map((j) => (j.id === resp.job.id ? resp.job : j)));
      setComposerNotice(
        `Submitted ${resp.job.company} · Captured ${resp.captured_answers_count} edit(s)`
      );
      setStageStep(1);
    } catch (err) {
      setComposerNotice(err instanceof Error ? err.message : "Mark submitted failed");
    }
  }

  async function handleUpdateDraftedAnswers(jobId: number, answers: DraftedAnswer[]) {
    setJobs((prev) =>
      prev.map((j) => (j.id === jobId ? { ...j, drafted_answers: answers } : j))
    );
    if (!demoMode) {
      try {
        await apiClient.updateJob(jobId, { drafted_answers: answers });
      } catch {
        // retain local draft until backend recovers
      }
    }
  }

  async function handleSelectResume(jobId: number, resumePath: string) {
    setJobs((prev) =>
      prev.map((j) => (j.id === jobId ? { ...j, resume_path: resumePath } : j))
    );
    if (!demoMode) {
      try {
        await apiClient.updateJob(jobId, { resume_path: resumePath });
      } catch {
        // ignore
      }
    }
  }

  async function handleGeneratePdf(jobId: number) {
    if (demoMode) {
      setPdfGeneratedMap((prev) => ({ ...prev, [jobId]: true }));
      const target = jobs.find((j) => j.id === jobId);
      if (target) {
        setJobs((prev) =>
          prev.map((j) =>
            j.id === jobId
              ? { ...j, resume_path: `${j.company}_${j.id}_Tailored.pdf` }
              : j
          )
        );
      }
      return;
    }

    const res = await apiClient.generateTailoredPdf(jobId);
    setPdfGeneratedMap((prev) => ({ ...prev, [jobId]: res.fact_check_passed }));
    if (res.resume_path) {
      setJobs((prev) =>
        prev.map((j) => (j.id === jobId ? { ...j, resume_path: res.resume_path } : j))
      );
    }
  }

  async function handleTransitionStatus(jobId: number, status: JobStatus) {
    if (demoMode) {
      setJobs((prev) => prev.map((j) => (j.id === jobId ? { ...j, status } : j)));
      return;
    }
    const updated = await apiClient.updateJob(jobId, { status });
    setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
  }

  async function handleToggleAutopilot() {
    const next = !daemonStatus.autopilot_enabled;
    setDaemonStatus((prev) => ({ ...prev, autopilot_enabled: next }));
    if (!demoMode) {
      const updated = await apiClient.toggleDaemon({ autopilot_enabled: next });
      setDaemonStatus(updated);
    }
  }

  async function handleSetLiveMode(live: boolean) {
    setDaemonStatus((prev) => ({
      ...prev,
      live_mode: live,
      mode: live ? "live" : "afk",
    }));
    if (!demoMode) {
      const updated = await apiClient.toggleDaemon({ live_mode: live });
      setDaemonStatus(updated);
    }
  }

  async function handleToggleJobSpy() {
    const next = !daemonStatus.jobspy_enabled;
    setDaemonStatus((prev) => ({ ...prev, jobspy_enabled: next }));
    if (!demoMode) {
      const updated = await apiClient.toggleDaemon({ jobspy_enabled: next });
      setDaemonStatus(updated);
    }
  }

  async function handleScanNow() {
    setScanBusy(true);
    try {
      if (demoMode) {
        setScanNotice("Demo Scan complete: 0 new duplicates · 6 portals verified");
        return;
      }
      const res = await apiClient.scanNow();
      await loadLiveWorkspace();
      setScanNotice(
        `Scouted ${res.scout.inserted} new · Evaluated ${res.worker.evaluated ?? 0}`
      );
    } finally {
      setScanBusy(false);
    }
  }

  async function handleSaveProfile(nextProfile: CandidateProfile) {
    setProfile(nextProfile);
    if (!demoMode) {
      const saved = await apiClient.saveProfile(nextProfile);
      setProfile(saved);
    }
  }

  async function handleSaveCredentials(payload: CredentialsUpsertRequest) {
    if (demoMode) {
      const normScope = payload.scope.trim().toLowerCase() || "default";
      setCredentials((prev) => {
        const filtered = prev.filter((c) => c.scope !== normScope);
        return [...filtered, { scope: normScope, configured: true, email: payload.email }];
      });
      return;
    }
    const saved = await apiClient.saveCredentials(payload);
    setCredentials((prev) => {
      const filtered = prev.filter((c) => c.scope !== saved.scope);
      return [...filtered, saved];
    });
  }

  async function handleAddLearnedAnswer(payload: LearnedAnswerCreateRequest) {
    if (demoMode) {
      const created: LearnedAnswer = {
        id: Date.now(),
        question_key: payload.question_text.toLowerCase().slice(0, 32),
        question_text: payload.question_text,
        field_type: payload.field_type || "text",
        answer: payload.answer,
        ats_scope: payload.ats_scope || "*",
        use_count: 1,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      };
      setLearnedAnswers((prev) => [created, ...prev]);
      return;
    }
    const saved = await apiClient.upsertLearnedAnswer(payload);
    setLearnedAnswers((prev) => [saved, ...prev.filter((item) => item.id !== saved.id)]);
  }

  async function handleDeleteLearnedAnswer(answerId: number) {
    if (demoMode) {
      setLearnedAnswers((prev) => prev.filter((item) => item.id !== answerId));
      return;
    }
    await apiClient.deleteLearnedAnswer(answerId);
    setLearnedAnswers((prev) => prev.filter((item) => item.id !== answerId));
  }

  return (
    <div className="min-h-screen bg-[#F4F8F8] text-[#3C1642]">
      <div className="max-w-7xl mx-auto p-3 sm:p-5">
        <div className="rounded-[12px] border border-[#3C1642]/30 bg-[#F4F8F8] overflow-hidden shadow-focal flex flex-col md:flex-row min-w-0">
          <Sidebar
            activeView={activeView}
            onSelectView={setActiveView}
            stagedCount={stagedCount}
            totalJobsCount={jobs.length}
            vramGb={vramGb}
            demoMode={demoMode}
            onToggleDemoMode={handleToggleDemoMode}
            onOpenProfileModal={() => setProfileModalOpen(true)}
          />

          <div className="flex-1 min-w-0 flex flex-col">
            <TopBar
              activeView={activeView}
              demoMode={demoMode}
              backendReachable={backendReachable}
              autopilotEnabled={daemonStatus.autopilot_enabled}
              liveMode={daemonStatus.live_mode}
              onToggleAutopilot={handleToggleAutopilot}
              onSetLiveMode={handleSetLiveMode}
            />

            <main className="p-4 sm:p-5 min-w-0">
              {activeView === "queue" && (
                <ReviewQueueView
                  jobs={jobs}
                  selectedJob={selectedJob}
                  stagedCount={stagedCount}
                  composerNotice={composerNotice}
                  stagingBusy={stagingBusy}
                  defaultResumeName={profile.default_resume_filename || "Firmware_SingleCol_v3.pdf"}
                  pdfGeneratedMap={pdfGeneratedMap}
                  stageStep={stageStep}
                  simRunning={simRunning}
                  authPreview={authPreview}
                  events={events}
                  onSelectJob={(id) => {
                    setSelectedJobId(id);
                    setAuthPreview(false);
                    setStageStep(1);
                  }}
                  onStageUrl={handleStageUrl}
                  onUpdateDraftedAnswers={handleUpdateDraftedAnswers}
                  onSelectResume={handleSelectResume}
                  onGeneratePdf={handleGeneratePdf}
                  onSetStageStep={(step) => {
                    setAuthPreview(false);
                    setStageStep(step);
                  }}
                  onRunAutoFill={handleRunAutoFill}
                  onPreviewAuthPause={handlePreviewAuthPause}
                  onResumeAuth={handleResumeAuth}
                  onMarkSubmitted={handleMarkSubmitted}
                />
              )}

              {activeView === "kanban" && (
                <KanbanView
                  jobs={jobs}
                  onInspectJob={(id) => {
                    setSelectedJobId(id);
                    setActiveView("queue");
                    setAuthPreview(false);
                    setStageStep(1);
                  }}
                  onTransitionStatus={handleTransitionStatus}
                />
              )}

              {activeView === "scout" && (
                <ScoutRulesView
                  jobs={jobs}
                  daemonStatus={daemonStatus}
                  scanBusy={scanBusy}
                  scanNotice={scanNotice}
                  onToggleAutopilot={handleToggleAutopilot}
                  onSetLiveMode={handleSetLiveMode}
                  onToggleJobSpy={handleToggleJobSpy}
                  onScanNow={handleScanNow}
                />
              )}
            </main>
          </div>
        </div>
      </div>

      <ProfileMemoryModal
        open={profileModalOpen}
        profile={profile}
        credentials={credentials}
        learnedAnswers={learnedAnswers}
        onClose={() => setProfileModalOpen(false)}
        onSaveProfile={handleSaveProfile}
        onSaveCredentials={handleSaveCredentials}
        onAddLearnedAnswer={handleAddLearnedAnswer}
        onDeleteLearnedAnswer={handleDeleteLearnedAnswer}
      />
    </div>
  );
}

export default App;
