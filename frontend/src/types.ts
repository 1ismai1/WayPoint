export type WorkspaceView = "queue" | "kanban" | "scout";

export type JobStatus =
  | "SCOUTED"
  | "REJECTED"
  | "READY_FOR_REVIEW"
  | "FILLING"
  | "NEEDS_HUMAN_AUTH"
  | "AWAITING_SUBMIT"
  | "SUBMITTED"
  | "SKIPPED"
  | "INTERVIEW";

export type AtsType =
  | "workday"
  | "greenhouse"
  | "lever"
  | "ashby"
  | "amd_icims"
  | "tesla_custom"
  | "ukg"
  | "generic";

export interface RubricItem {
  section?: string;
  name?: string;
  label?: string;
  score: number | string;
  notes?: string;
  note?: string;
}

export interface DraftedAnswer {
  question: string;
  answer: string;
  /** "form": read from the live application form after auto-fill. */
  source?: string;
  field?: Record<string, unknown>;
}

export interface UpdateAnswersResponse {
  job: Job;
  applied: string[];
  not_found: string[];
}

export interface Job {
  id: number;
  url: string;
  listing_url?: string | null;
  title: string;
  company: string;
  location: string | null;
  posted_at?: string | null;
  source: string;
  ats_type: AtsType | string | null;
  description: string | null;
  status: JobStatus;
  fit_score: number | null;
  career_ops_tier: number | null;
  dealbreaker_reason: string | null;
  term_months: string | number | null;
  term_unknown: boolean;
  rubric: RubricItem[];
  matched_keywords: string[];
  missing_keywords: string[];
  drafted_answers: DraftedAnswer[];
  resume_path: string | null;
  notes: string | null;
  user_fit_score?: number | null;
  user_grade_note?: string | null;
  created_at: string | null;
  updated_at: string | null;
  deduplicated?: boolean;
}

export interface StageUrlRequest {
  url: string;
  title?: string | null;
  company?: string | null;
  location?: string | null;
  jd_text?: string | null;
  source?: string;
  promote_to_ready?: boolean;
}

export interface JobUpdateRequest {
  status?: JobStatus | null;
  drafted_answers?: DraftedAnswer[] | null;
  resume_path?: string | null;
  notes?: string | null;
  title?: string | null;
  company?: string | null;
  location?: string | null;
  user_fit_score?: number | null;
  user_grade_note?: string | null;
  clear_user_grade?: boolean;
}

export interface GeneratePdfResponse {
  pdf_path: string;
  resume_path: string | null;
  used_fallback: boolean;
  fact_check_passed: boolean;
  diff_report: string;
}

export interface MarkSubmittedResponse {
  job: Job;
  captured_answers_count: number;
  ledger_path: string;
}

export interface AutoApplyEvent {
  job_id: number;
  stage: string;
  message: string;
  status: JobStatus | string;
  timestamp: string;
  data: Record<string, unknown>;
}

export interface FlagshipArtifact {
  name: string;
  url: string;
  summary: string;
}

export interface CandidateProfile {
  full_name: string;
  first_name: string;
  last_name: string;
  email: string;
  phone: string;
  address: string;
  city: string;
  province_state: string;
  postal_code: string;
  country: string;
  location: string;
  linkedin_url: string;
  github_url: string;
  portfolio_url: string;
  university: string;
  degree: string;
  major: string;
  graduation_date: string;
  gpa: string;
  current_year_of_study: string;
  citizenships: string[];
  work_authorization_canada: boolean;
  work_authorization_us: boolean;
  authorized_countries: string[];
  j1_eligible: boolean;
  enrolled_in_coop: boolean;
  available_terms: string[];
  preferred_term_lengths_months: number[];
  requires_sponsorship_canada: boolean;
  requires_sponsorship_us: boolean;
  requires_sponsorship: boolean;
  gender: string;
  ethnicity: string;
  veteran_status: string;
  disability_status: string;
  eeo_disclosures: Record<string, string>;
  headline: string;
  target_roles: string[];
  core_stack: string[];
  flagship_artifacts: FlagshipArtifact[];
  default_resume_filename: string | null;
}

export interface LearnedAnswer {
  id: number;
  question_key: string;
  question_text: string;
  field_type: string;
  answer: string;
  ats_scope: string;
  use_count: number;
  created_at: string | null;
  updated_at: string | null;
}

export interface LearnedAnswerCreateRequest {
  question_text: string;
  answer: string;
  field_type?: string;
  ats_scope?: string;
}

export interface CredentialStatus {
  scope: string;
  configured: boolean;
  email: string;
}

export interface CredentialsUpsertRequest {
  scope: string;
  email: string;
  password: string;
}

export interface DaemonStatus {
  autopilot_enabled: boolean;
  live_mode: boolean;
  mode: "live" | "afk";
  jobspy_enabled: boolean;
  last_scout_at: string | null;
  current_job_id: number | null;
  status_message: string | null;
  scheduler_running: boolean;
  next_run_at: string | null;
  updated_at: string | null;
  scan_running?: boolean;
  last_scan_result?: ScanNowResponse | null;
  last_scan_error?: string | null;
  unscored_count?: number;
  grade_running?: boolean;
  last_grade_result?: {
    evaluated: number;
    promoted: number;
    rejected: number;
    kept_scouted: number;
    errors: number;
  } | null;
  last_grade_error?: string | null;
}

export interface ScanStartResponse {
  started: boolean;
  scan_running: boolean;
}

export interface DaemonToggleRequest {
  autopilot_enabled?: boolean;
  live_mode?: boolean;
  jobspy_enabled?: boolean;
}

export interface ScanNowResponse {
  scout: {
    inserted: number;
    skipped_duplicates?: number;
    direct_links_checked?: number;
    direct_links_found?: number;
    [key: string]: unknown;
  };
  worker: {
    evaluated?: number;
    live_mode?: boolean;
    dispatched_job_id?: number | null;
    dispatch_status?: string | null;
    dispatch_error?: string | null;
    [key: string]: unknown;
  };
}

export interface OllamaModelInfo {
  name?: string;
  size_vram?: number;
  size?: number;
}

export interface TelemetryEvent {
  id: number;
  timestamp: string;
  category: string;
  stage: string;
  message: string;
  data: Record<string, unknown>;
}

export interface TelemetrySnapshot {
  phase: string;
  scout: {
    running: boolean;
    total_found: number;
    inserted: number;
    duplicates: number;
    sources: Record<string, number>;
    message: string;
  };
  grading: {
    running: boolean;
    done: number;
    total: number;
    current_job_id: number | null;
    current_company: string | null;
    current_title: string | null;
    avg_s_per_job: number | null;
    eta_seconds: number | null;
    model: string | null;
    last_verdict: string | null;
  };
  fill: {
    running: boolean;
    job_id: number | null;
    company: string | null;
    stage: string | null;
    tier: number | null;
    fields_filled: number;
    fields_total: number;
    current_selector: string | null;
    started_at: string | null;
    last_progress_at: string | null;
    stall_seconds: number;
    stalled: boolean;
  };
  ollama: {
    reachable: boolean | null;
    loaded_models: OllamaModelInfo[];
    cold_loading: boolean;
    load_elapsed_s: number;
  };
  gemini: {
    daily_requests: number;
    daily_limit: number;
    free?: { configured: boolean; requests: number; limit: number; exhausted: boolean };
    active_key?: "free" | "paid";
    last_key_used?: string;
  };
  recent_events: TelemetryEvent[];
}
