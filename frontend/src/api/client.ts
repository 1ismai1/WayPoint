import type {
  AutoApplyEvent,
  CandidateProfile,
  CredentialStatus,
  CredentialsUpsertRequest,
  DaemonStatus,
  DaemonToggleRequest,
  DraftedAnswer,
  GeneratePdfResponse,
  Job,
  JobStatus,
  JobUpdateRequest,
  LearnedAnswer,
  LearnedAnswerCreateRequest,
  MarkSubmittedResponse,
  ScanStartResponse,
  StageUrlRequest,
  TelemetryEvent,
  TelemetrySnapshot,
  UpdateAnswersResponse,
} from "../types";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {},
  timeoutMs = 15000
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetch(path, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...(init.headers || {}),
      },
      signal: controller.signal,
    });

    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try {
        const body = (await response.json()) as { detail?: string };
        if (body && body.detail) detail = body.detail;
      } catch {
        // ignore JSON parse failure on error body
      }
      throw new ApiError(detail, response.status);
    }

    return (await response.json()) as T;
  } finally {
    clearTimeout(timer);
  }
}

export const apiClient = {
  fetchJobs(status?: JobStatus): Promise<Job[]> {
    const query = status ? `?status=${encodeURIComponent(status)}` : "";
    return requestJson<Job[]>(`/api/jobs${query}`, {}, 5000);
  },

  stageJobUrl(payload: StageUrlRequest): Promise<Job> {
    return requestJson<Job>(
      "/api/jobs/stage-url",
      { method: "POST", body: JSON.stringify(payload) },
      60000
    );
  },

  updateJob(jobId: number, payload: JobUpdateRequest): Promise<Job> {
    return requestJson<Job>(`/api/jobs/${jobId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  rejectJob(jobId: number): Promise<Job> {
    return requestJson<Job>(`/api/jobs/${jobId}/reject`, { method: "POST", body: "{}" });
  },

  generateTailoredPdf(jobId: number): Promise<GeneratePdfResponse> {
    return requestJson<GeneratePdfResponse>(
      `/api/jobs/${jobId}/generate-pdf`,
      { method: "POST" },
      90000
    );
  },

  startAutoApply(jobId: number): Promise<Job> {
    return requestJson<Job>(`/api/auto-apply/${jobId}`, { method: "POST" }, 180000);
  },

  resumeAutoApply(jobId: number): Promise<Job> {
    return requestJson<Job>(
      `/api/auto-apply/${jobId}/resume`,
      { method: "POST" },
      180000
    );
  },

  updateScreeningAnswers(jobId: number, answers: DraftedAnswer[]): Promise<UpdateAnswersResponse> {
    return requestJson<UpdateAnswersResponse>(
      `/api/auto-apply/${jobId}/answers`,
      { method: "POST", body: JSON.stringify({ answers }) },
      30000
    );
  },

  reportFailure(jobId: number, note: string): Promise<{ ok: boolean; folder: string }> {
    return requestJson<{ ok: boolean; folder: string }>(
      `/api/auto-apply/${jobId}/failure-report`,
      { method: "POST", body: JSON.stringify({ note }) },
      90000
    );
  },

  markJobSubmitted(jobId: number): Promise<MarkSubmittedResponse> {
    return requestJson<MarkSubmittedResponse>(
      `/api/auto-apply/${jobId}/mark-submitted`,
      { method: "POST" },
      30000
    );
  },

  subscribeAutoApplyEvents(
    onEvent: (event: AutoApplyEvent) => void,
    onError?: () => void
  ): () => void {
    if (typeof EventSource === "undefined") {
      return () => {};
    }
    const source = new EventSource("/api/auto-apply/events");
    source.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data) as AutoApplyEvent;
        onEvent(parsed);
      } catch {
        // ignore malformed keepalive payloads
      }
    };
    source.onerror = () => {
      if (onError) onError();
    };
    return () => {
      source.close();
    };
  },

  fetchProfile(): Promise<CandidateProfile> {
    return requestJson<CandidateProfile>("/api/profile", {}, 5000);
  },

  saveProfile(profile: CandidateProfile): Promise<CandidateProfile> {
    return requestJson<CandidateProfile>("/api/profile", {
      method: "PUT",
      body: JSON.stringify(profile),
    });
  },

  fetchLearnedAnswers(): Promise<LearnedAnswer[]> {
    return requestJson<LearnedAnswer[]>("/api/learned-answers", {}, 5000);
  },

  upsertLearnedAnswer(payload: LearnedAnswerCreateRequest): Promise<LearnedAnswer> {
    return requestJson<LearnedAnswer>("/api/learned-answers", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  deleteLearnedAnswer(answerId: number): Promise<{ deleted: boolean; id: number }> {
    return requestJson<{ deleted: boolean; id: number }>(
      `/api/learned-answers/${answerId}`,
      { method: "DELETE" }
    );
  },

  fetchCredentials(): Promise<CredentialStatus[]> {
    return requestJson<CredentialStatus[]>("/api/credentials", {}, 5000);
  },

  saveCredentials(payload: CredentialsUpsertRequest): Promise<CredentialStatus> {
    return requestJson<CredentialStatus>("/api/credentials", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  fetchResumes(): Promise<{ resumes: string[] }> {
    return requestJson<{ resumes: string[] }>("/api/profile/resumes", {}, 5000);
  },

  deleteCredentials(scope: string): Promise<{ deleted: boolean; scope: string }> {
    return requestJson<{ deleted: boolean; scope: string }>(
      `/api/credentials/${encodeURIComponent(scope)}`,
      { method: "DELETE" }
    );
  },

  fetchTelemetrySnapshot(probe = false): Promise<TelemetrySnapshot> {
    const query = probe ? "?probe=true" : "";
    return requestJson<TelemetrySnapshot>(`/api/telemetry/snapshot${query}`, {}, 5000);
  },

  subscribeTelemetryEvents(
    onEvent: (event: TelemetryEvent) => void,
    onError?: () => void
  ): () => void {
    if (typeof EventSource === "undefined") {
      return () => {};
    }
    const source = new EventSource("/api/events");
    source.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data) as TelemetryEvent;
        onEvent(parsed);
      } catch {
        // ignore keepalive parse noise
      }
    };
    source.onerror = () => {
      if (onError) onError();
    };
    return () => {
      source.close();
    };
  },

  testInbox(): Promise<{ configured: boolean; ok: boolean }> {
    return requestJson<{ configured: boolean; ok: boolean }>(
      "/api/credentials/inbox/test",
      {},
      30000
    );
  },

  fetchDaemonStatus(): Promise<DaemonStatus> {
    return requestJson<DaemonStatus>("/api/daemon/status", {}, 5000);
  },

  toggleDaemon(payload: DaemonToggleRequest): Promise<DaemonStatus> {
    return requestJson<DaemonStatus>("/api/daemon/toggle", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  /** AI-grades the next `count` unscored jobs in the background; poll fetchDaemonStatus(). */
  gradeBatch(count = 10): Promise<{ started: boolean; busy: boolean }> {
    return requestJson<{ started: boolean; busy: boolean }>(
      `/api/daemon/grade?count=${count}`,
      { method: "POST" },
      15000
    );
  },

  /** Re-runs the AI grade for one job in the background (~1-2 min with the 35B). */
  regradeJob(jobId: number): Promise<{ started: boolean; busy: boolean }> {
    return requestJson<{ started: boolean; busy: boolean }>(
      `/api/daemon/regrade/${jobId}`,
      { method: "POST" },
      15000
    );
  },

  /** Stop button: cancels any running fill, scan, grading or autopilot cycle. */
  stopAll(): Promise<{ stopped: string[] }> {
    return requestJson<{ stopped: string[] }>("/api/daemon/stop", { method: "POST" }, 10000);
  },

  /** Starts a scan in the background; poll fetchDaemonStatus() for progress. */
  scanNow(): Promise<ScanStartResponse> {
    return requestJson<ScanStartResponse>("/api/daemon/scan-now", { method: "POST" }, 15000);
  },
};
