import type { JobStatus } from "../types";

const ATS_NAMES: Record<string, string> = {
  workday: "Workday",
  greenhouse: "Greenhouse",
  lever: "Lever",
  ashby: "Ashby",
  icims: "iCIMS",
  amd_icims: "iCIMS",
  tesla_custom: "Tesla",
  eightfold: "Eightfold",
  ukg: "UKG",
  smartrecruiters: "SmartRecruiters",
  phenom: "Phenom",
  generic: "Company site",
};

/** Human name for an ATS key, e.g. "tesla_custom" -> "Tesla". */
export function atsName(atsType: string | null | undefined): string {
  const key = (atsType || "workday").toLowerCase();
  if (ATS_NAMES[key]) return ATS_NAMES[key];
  const words = key.replace(/[_-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Company site";
}

const STATUS_NAMES: Record<JobStatus, string> = {
  SCOUTED: "Scouted",
  REJECTED: "Rejected",
  READY_FOR_REVIEW: "Ready for review",
  FILLING: "Filling",
  NEEDS_HUMAN_AUTH: "Needs you",
  AWAITING_SUBMIT: "Ready to submit",
  SUBMITTED: "Submitted",
  SKIPPED: "Apply yourself",
  INTERVIEW: "Interview",
};

/** Human label for a job status, e.g. "READY_FOR_REVIEW" -> "Ready for review". */
export function statusName(status: JobStatus | string): string {
  return STATUS_NAMES[status as JobStatus] || String(status).toLowerCase().replace(/_/g, " ");
}

/** "10-month term (not 3/4/6/8)" / "8-month term" / null when the term is unknown. */
export function termText(term: string | number | null | undefined): string | null {
  const value = term === null || term === undefined ? "" : String(term).trim();
  if (!value || value === "unknown") return null;
  const months = (value.match(/\d+/g) || []).map(Number);
  const wanted = months.some((m) => m === 3 || m === 4 || m === 6 || m === 8);
  return `${value}-month term${months.length && !wanted ? " (not 3/4/6/8)" : ""}`;
}
