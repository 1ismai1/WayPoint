import { useEffect, useRef, useState } from "react";
import { apiClient } from "../api/client";
import type {
  CandidateProfile,
  CredentialStatus,
  CredentialsUpsertRequest,
  LearnedAnswer,
  LearnedAnswerCreateRequest,
} from "../types";

interface ProfileMemoryModalProps {
  open: boolean;
  demoMode?: boolean;
  profile: CandidateProfile;
  credentials: CredentialStatus[];
  learnedAnswers: LearnedAnswer[];
  errorMessage?: string;
  onClearError?: () => void;
  onClose: () => void;
  onSaveProfile: (profile: CandidateProfile) => Promise<boolean>;
  onSaveCredentials: (payload: CredentialsUpsertRequest) => Promise<boolean>;
  onDeleteCredentials?: (scope: string) => Promise<boolean>;
  onAddLearnedAnswer: (payload: LearnedAnswerCreateRequest) => Promise<boolean>;
  onDeleteLearnedAnswer: (answerId: number) => Promise<boolean>;
}

type ModalTab = "profile" | "credentials" | "memory";

export function ProfileMemoryModal({
  open,
  demoMode = false,
  profile,
  credentials,
  learnedAnswers,
  errorMessage,
  onClearError,
  onClose,
  onSaveProfile,
  onSaveCredentials,
  onDeleteCredentials,
  onAddLearnedAnswer,
  onDeleteLearnedAnswer,
}: ProfileMemoryModalProps) {
  const [tab, setTab] = useState<ModalTab>("profile");
  const [draftProfile, setDraftProfile] = useState<CandidateProfile>(profile);
  const [profileNotice, setProfileNotice] = useState("");

  const [credScope, setCredScope] = useState("workday");
  const [credEmail, setCredEmail] = useState("");
  const [credPassword, setCredPassword] = useState("");
  const [credNotice, setCredNotice] = useState("");

  const [newQuestion, setNewQuestion] = useState("");
  const [newAnswer, setNewAnswer] = useState("");
  const [newScope, setNewScope] = useState("*");

  const wasOpenRef = useRef(false);

  // Sync draft only when opening (never clobber active edits on background refresh) and clear secrets on close.
  useEffect(() => {
    if (open && !wasOpenRef.current) {
      setDraftProfile(profile);
      setProfileNotice("");
      setCredNotice("");
    }
    if (!open && wasOpenRef.current) {
      setCredPassword("");
    }
    wasOpenRef.current = open;
  }, [open, profile]);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  async function handleProfileSubmit(e: React.FormEvent) {
    e.preventDefault();
    setProfileNotice("");
    const ok = await onSaveProfile(draftProfile);
    if (ok) {
      setProfileNotice("Profile saved to local profile store.");
    }
  }

  async function handleCredSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!credEmail.trim() || !credPassword) return;
    setCredNotice("");
    const ok = await onSaveCredentials({
      scope: credScope.trim() || "default",
      email: credEmail.trim(),
      password: credPassword,
    });
    if (ok) {
      setCredPassword("");
      setCredNotice(`Saved ${credScope} credentials in OS keyring (write-only).`);
      if (!demoMode && credScope.trim().toLowerCase() === "inbox") {
        try {
          const res = await apiClient.testInbox();
          setCredNotice(
            res.ok
              ? "Gmail connected: verification emails will be handled for you."
              : "Gmail login failed: check the address and the 16-letter app password."
          );
        } catch {
          setCredNotice("Saved, but couldn't test the Gmail login right now.");
        }
      }
    }
  }

  async function handleAddMemory(e: React.FormEvent) {
    e.preventDefault();
    if (!newQuestion.trim() || !newAnswer.trim()) return;
    const ok = await onAddLearnedAnswer({
      question_text: newQuestion.trim(),
      answer: newAnswer.trim(),
      field_type: "text",
      ats_scope: newScope.trim() || "*",
    });
    if (ok) {
      setNewQuestion("");
      setNewAnswer("");
    }
  }

  return (
    <div
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      className="fixed inset-0 z-50 bg-[#07060c]/60 backdrop-blur-[6px] flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Profile and Memory Vault"
    >
      <div className="w-full max-w-3xl rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] shadow-focal overflow-hidden max-h-[90vh] flex flex-col">
        <div className="px-5 py-3.5 hero-wash text-white flex items-center justify-between gap-3">
          <div>
            <div className="text-xs wp-mono mono-eyebrow text-white/85">
              IDENTITY · KEYRING · LEARNED MEMORY
            </div>
            <h2 className="wp-display text-lg font-semibold text-white mt-0.5">
              Profile, Compliance &amp; Memory Vault
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="tactile-btn px-3 py-1 rounded-[var(--wp-r-sm)] border border-white/30 bg-white/15 hover:bg-white/25 text-xs wp-mono text-white cursor-pointer"
          >
            CLOSE
          </button>
        </div>

        <div className="px-5 py-2.5 bg-[var(--wp-stone)] border-b border-[var(--wp-border)] flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => {
              setTab("profile");
              onClearError?.();
            }}
            className={`tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] text-xs wp-mono cursor-pointer ${
              tab === "profile"
                ? "bg-[var(--wp-brand)] text-white font-semibold"
                : "bg-[var(--wp-surface)] border border-[var(--wp-border)] text-[var(--wp-ink)]"
            }`}
          >
            PII &amp; Compliance
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("credentials");
              onClearError?.();
            }}
            className={`tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] text-xs wp-mono cursor-pointer ${
              tab === "credentials"
                ? "bg-[var(--wp-brand)] text-white font-semibold"
                : "bg-[var(--wp-surface)] border border-[var(--wp-border)] text-[var(--wp-ink)]"
            }`}
          >
            Keyring Credentials
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("memory");
              onClearError?.();
            }}
            className={`tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] text-xs wp-mono cursor-pointer ${
              tab === "memory"
                ? "bg-[var(--wp-brand)] text-white font-semibold"
                : "bg-[var(--wp-surface)] border border-[var(--wp-border)] text-[var(--wp-ink)]"
            }`}
          >
            Learned Answers ({learnedAnswers.length})
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-4 text-xs text-[var(--wp-ink)]">
          {errorMessage && (
            <div
              role="alert"
              className="p-2.5 rounded-[var(--wp-r-md)] border border-[var(--wp-danger)]/40 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] wp-mono"
            >
              {errorMessage}
            </div>
          )}

          {tab === "profile" && (
            <form onSubmit={handleProfileSubmit} className="space-y-4">
              {profileNotice && (
                <div className="p-2.5 rounded-[var(--wp-r-md)] border border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-done)] wp-mono font-medium">
                  {profileNotice}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="prof-fullname" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                    Full Name
                  </label>
                  <input
                    id="prof-fullname"
                    type="text"
                    value={draftProfile.full_name}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, full_name: e.target.value })
                    }
                    className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] px-2.5 py-1.5 text-[var(--wp-ink)]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-email" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                    Email
                  </label>
                  <input
                    id="prof-email"
                    type="email"
                    value={draftProfile.email}
                    onChange={(e) => setDraftProfile({ ...draftProfile, email: e.target.value })}
                    className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] px-2.5 py-1.5 text-[var(--wp-ink)]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-location" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                    Location
                  </label>
                  <input
                    id="prof-location"
                    type="text"
                    value={draftProfile.location}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, location: e.target.value })
                    }
                    className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] px-2.5 py-1.5 text-[var(--wp-ink)]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-degree" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                    Degree &amp; Major
                  </label>
                  <input
                    id="prof-degree"
                    type="text"
                    value={draftProfile.degree}
                    onChange={(e) => setDraftProfile({ ...draftProfile, degree: e.target.value })}
                    className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] px-2.5 py-1.5 text-[var(--wp-ink)]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-github" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                    GitHub URL
                  </label>
                  <input
                    id="prof-github"
                    type="text"
                    value={draftProfile.github_url}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, github_url: e.target.value })
                    }
                    className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] px-2.5 py-1.5 text-[var(--wp-ink)] wp-mono"
                  />
                </div>
                <div>
                  <label htmlFor="prof-portfolio" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                    Portfolio URL
                  </label>
                  <input
                    id="prof-portfolio"
                    type="text"
                    value={draftProfile.portfolio_url}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, portfolio_url: e.target.value })
                    }
                    className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] px-2.5 py-1.5 text-[var(--wp-ink)] wp-mono"
                  />
                </div>
              </div>

              <details className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3 space-y-3">
                <summary className="cursor-pointer wp-mono font-semibold text-[var(--wp-brand)]">
                  MORE IDENTITY, EDUCATION &amp; ADDRESS FIELDS
                </summary>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 pt-2">
                  <div>
                    <label htmlFor="prof-first" className="block wp-mono text-[var(--wp-muted)] mb-1">First Name</label>
                    <input id="prof-first" type="text" value={draftProfile.first_name} onChange={(e) => setDraftProfile({ ...draftProfile, first_name: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-last" className="block wp-mono text-[var(--wp-muted)] mb-1">Last Name</label>
                    <input id="prof-last" type="text" value={draftProfile.last_name} onChange={(e) => setDraftProfile({ ...draftProfile, last_name: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-phone" className="block wp-mono text-[var(--wp-muted)] mb-1">Phone</label>
                    <input id="prof-phone" type="text" value={draftProfile.phone} onChange={(e) => setDraftProfile({ ...draftProfile, phone: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-uni" className="block wp-mono text-[var(--wp-muted)] mb-1">University</label>
                    <input id="prof-uni" type="text" value={draftProfile.university} onChange={(e) => setDraftProfile({ ...draftProfile, university: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-major" className="block wp-mono text-[var(--wp-muted)] mb-1">Major</label>
                    <input id="prof-major" type="text" value={draftProfile.major} onChange={(e) => setDraftProfile({ ...draftProfile, major: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-grad" className="block wp-mono text-[var(--wp-muted)] mb-1">Graduation (YYYY-MM)</label>
                    <input id="prof-grad" type="text" value={draftProfile.graduation_date} onChange={(e) => setDraftProfile({ ...draftProfile, graduation_date: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-city" className="block wp-mono text-[var(--wp-muted)] mb-1">City</label>
                    <input id="prof-city" type="text" value={draftProfile.city} onChange={(e) => setDraftProfile({ ...draftProfile, city: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-prov" className="block wp-mono text-[var(--wp-muted)] mb-1">Province / State</label>
                    <input id="prof-prov" type="text" value={draftProfile.province_state} onChange={(e) => setDraftProfile({ ...draftProfile, province_state: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div>
                    <label htmlFor="prof-postal" className="block wp-mono text-[var(--wp-muted)] mb-1">Postal / ZIP</label>
                    <input id="prof-postal" type="text" value={draftProfile.postal_code} onChange={(e) => setDraftProfile({ ...draftProfile, postal_code: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)]" />
                  </div>
                  <div className="sm:col-span-2">
                    <label htmlFor="prof-linkedin" className="block wp-mono text-[var(--wp-muted)] mb-1">LinkedIn URL</label>
                    <input id="prof-linkedin" type="text" value={draftProfile.linkedin_url} onChange={(e) => setDraftProfile({ ...draftProfile, linkedin_url: e.target.value })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)] wp-mono" />
                  </div>
                  <div>
                    <label htmlFor="prof-defpdf" className="block wp-mono text-[var(--wp-muted)] mb-1">Default Resume PDF</label>
                    <input id="prof-defpdf" type="text" value={draftProfile.default_resume_filename ?? ""} onChange={(e) => setDraftProfile({ ...draftProfile, default_resume_filename: e.target.value || null })} className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2 py-1 text-[var(--wp-ink)] wp-mono" />
                  </div>
                </div>
              </details>

              <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3 space-y-2">
                <div className="wp-mono text-[var(--wp-brand)] font-semibold">
                  WORK AUTHORIZATION &amp; CO-OP COMPLIANCE
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <label className="flex items-center gap-2 text-[var(--wp-ink)]">
                    <input
                      type="checkbox"
                      checked={draftProfile.work_authorization_canada}
                      onChange={(e) =>
                        setDraftProfile({
                          ...draftProfile,
                          work_authorization_canada: e.target.checked,
                        })
                      }
                    />
                    Authorized to work in Canada
                  </label>
                  <label className="flex items-center gap-2 text-[var(--wp-ink)]">
                    <input
                      type="checkbox"
                      checked={draftProfile.j1_eligible}
                      onChange={(e) =>
                        setDraftProfile({ ...draftProfile, j1_eligible: e.target.checked })
                      }
                    />
                    US J-1 Student Intern Eligible
                  </label>
                  <label className="flex items-center gap-2 text-[var(--wp-ink)]">
                    <input
                      type="checkbox"
                      checked={draftProfile.enrolled_in_coop}
                      onChange={(e) =>
                        setDraftProfile({ ...draftProfile, enrolled_in_coop: e.target.checked })
                      }
                    />
                    Enrolled in Accredited Co-op
                  </label>
                  <label className="flex items-center gap-2 text-[var(--wp-ink)]">
                    <input
                      type="checkbox"
                      checked={draftProfile.requires_sponsorship_us}
                      onChange={(e) =>
                        setDraftProfile({
                          ...draftProfile,
                          requires_sponsorship_us: e.target.checked,
                        })
                      }
                    />
                    Requires US Visa Sponsorship (J-1)
                  </label>
                </div>
              </div>

              <div className="flex justify-end">
                <button
                  type="submit"
                  className="tactile-btn px-4 py-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white wp-mono font-semibold cursor-pointer"
                >
                  Save Profile
                </button>
              </div>
            </form>
          )}

          {tab === "credentials" && (
            <div className="space-y-4">
              <div className="p-3 rounded-[var(--wp-r-md)] border border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-done)] wp-mono">
                Write-Only OS Keyring — stored passwords are never returned by FastAPI or held in
                frontend state.
              </div>
              <div className="text-[var(--wp-smoke)] wp-mono">
                Scope <b>everything</b> = login used on any job site. Scope <b>inbox</b> = Gmail +
                app password. Scope <b>gemini</b> = optional Tier 4 API key.
              </div>

              {credNotice && (
                <div className="p-2.5 rounded-[var(--wp-r-md)] border border-[var(--wp-border-strong)] bg-[var(--wp-canvas)] text-[var(--wp-ink)] wp-mono">
                  {credNotice}
                </div>
              )}

              <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] divide-y divide-[var(--wp-border)]">
                {credentials.length === 0 ? (
                  <div className="p-4 text-center text-[var(--wp-muted)] wp-mono">
                    No credential scopes saved yet.
                  </div>
                ) : (
                  credentials.map((cred) => (
                    <div
                      key={cred.scope}
                      className="px-3 py-2 flex items-center justify-between gap-2"
                    >
                      <div>
                        <span className="wp-mono font-semibold text-[var(--wp-ink)]">
                          {cred.scope}
                        </span>
                        <span className="text-[var(--wp-muted)] ml-2 wp-mono">{cred.email}</span>
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="px-2 py-0.5 rounded-full bg-[var(--wp-done-mist)] wp-mono text-[var(--wp-done)] font-semibold">
                          {cred.configured ? "CONFIGURED" : "UNSET"}
                        </span>
                        {onDeleteCredentials && (
                          <button
                            type="button"
                            onClick={() => onDeleteCredentials(cred.scope)}
                            className="px-2 py-0.5 rounded-full border border-[var(--wp-danger)]/35 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] wp-mono cursor-pointer"
                          >
                            Remove
                          </button>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </div>

              <form
                onSubmit={handleCredSubmit}
                className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3.5 space-y-3"
              >
                <div className="wp-mono font-semibold text-[var(--wp-ink)]">
                  ADD / ROTATE ATS CREDENTIAL
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                  <div>
                    <label htmlFor="cred-scope" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                      Scope
                    </label>
                    <input
                      id="cred-scope"
                      type="text"
                      value={credScope}
                      onChange={(e) => setCredScope(e.target.value)}
                      className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 wp-mono text-[var(--wp-ink)]"
                    />
                  </div>
                  <div>
                    <label htmlFor="cred-email" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                      Account Email
                    </label>
                    <input
                      id="cred-email"
                      type="email"
                      value={credEmail}
                      onChange={(e) => setCredEmail(e.target.value)}
                      placeholder="candidate@example.com"
                      className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 wp-mono text-[var(--wp-ink)]"
                    />
                  </div>
                  <div>
                    <label htmlFor="cred-password" className="block wp-mono text-[var(--wp-smoke)] mb-1">
                      Password
                    </label>
                    <input
                      id="cred-password"
                      type="password"
                      autoComplete="new-password"
                      value={credPassword}
                      onChange={(e) => setCredPassword(e.target.value)}
                      placeholder="Write-only"
                      className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 wp-mono text-[var(--wp-ink)]"
                    />
                  </div>
                </div>
                <div className="flex justify-end">
                  <button
                    type="submit"
                    className="tactile-btn px-4 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white wp-mono font-semibold cursor-pointer"
                  >
                    Save to Keyring
                  </button>
                </div>
              </form>
            </div>
          )}

          {tab === "memory" && (
            <div className="space-y-4">
              <form
                onSubmit={handleAddMemory}
                className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3.5 space-y-2.5"
              >
                <div className="wp-mono font-semibold text-[var(--wp-ink)]">
                  MEMORIZE SCREENING ANSWER
                </div>
                <input
                  type="text"
                  aria-label="Screening question text"
                  value={newQuestion}
                  onChange={(e) => setNewQuestion(e.target.value)}
                  placeholder="Screening question text..."
                  className="w-full rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 text-[var(--wp-ink)]"
                />
                <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
                  <input
                    type="text"
                    aria-label="Preferred answer"
                    value={newAnswer}
                    onChange={(e) => setNewAnswer(e.target.value)}
                    placeholder="Preferred answer..."
                    className="sm:col-span-3 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 text-[var(--wp-ink)]"
                  />
                  <input
                    type="text"
                    aria-label="Scope"
                    value={newScope}
                    onChange={(e) => setNewScope(e.target.value)}
                    placeholder="Scope (* or workday)"
                    className="rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 wp-mono text-[var(--wp-ink)]"
                  />
                </div>
                <div className="flex justify-end">
                  <button
                    type="submit"
                    className="tactile-btn px-3.5 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white wp-mono font-semibold cursor-pointer"
                  >
                    Add Answer
                  </button>
                </div>
              </form>

              <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] divide-y divide-[var(--wp-border)]">
                {learnedAnswers.length === 0 ? (
                  <div className="p-4 text-center text-[var(--wp-muted)] wp-mono">
                    No learned answers saved yet.
                  </div>
                ) : (
                  learnedAnswers.map((item) => (
                    <div
                      key={item.id}
                      className="p-3 flex items-start justify-between gap-3 bg-[var(--wp-surface)]"
                    >
                      <div className="space-y-1 min-w-0">
                        <div className="font-medium text-[var(--wp-ink)]">{item.question_text}</div>
                        <div className="text-[var(--wp-done)]">{item.answer}</div>
                        <div className="wp-mono text-[var(--wp-muted)]">
                          scope: {item.ats_scope} · used {item.use_count}x
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => onDeleteLearnedAnswer(item.id)}
                        className="px-2.5 py-1 rounded-[var(--wp-r-sm)] border border-[var(--wp-danger)]/35 bg-[var(--wp-danger-mist)] hover:bg-[var(--wp-danger)] hover:text-white text-[var(--wp-danger)] wp-mono cursor-pointer shrink-0 transition"
                      >
                        Delete
                      </button>
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
