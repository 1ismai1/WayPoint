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
