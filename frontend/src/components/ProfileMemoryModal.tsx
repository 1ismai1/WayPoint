import { useEffect, useState } from "react";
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
  profile: CandidateProfile;
  credentials: CredentialStatus[];
  learnedAnswers: LearnedAnswer[];
  errorMessage?: string;
  onClearError?: () => void;
  onClose: () => void;
  onSaveProfile: (profile: CandidateProfile) => Promise<boolean>;
  onSaveCredentials: (payload: CredentialsUpsertRequest) => Promise<boolean>;
  onAddLearnedAnswer: (payload: LearnedAnswerCreateRequest) => Promise<boolean>;
  onDeleteLearnedAnswer: (answerId: number) => Promise<boolean>;
}

type ModalTab = "profile" | "credentials" | "memory";

export function ProfileMemoryModal({
  open,
  profile,
  credentials,
  learnedAnswers,
  errorMessage,
  onClearError,
  onClose,
  onSaveProfile,
  onSaveCredentials,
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

  // Re-sync the draft each time the modal opens so abandoned edits/notices don't linger.
  useEffect(() => {
    if (!open) return;
    setDraftProfile(profile);
    setProfileNotice("");
    setCredNotice("");
  }, [profile, open]);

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
      if (credScope.trim().toLowerCase() === "inbox") {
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
      className="fixed inset-0 z-50 bg-[#3C1642]/60 backdrop-blur-[2px] flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Profile and Memory Vault"
    >
      <div className="w-full max-w-3xl rounded-[12px] border border-[#3C1642]/40 bg-white shadow-focal overflow-hidden max-h-[90vh] flex flex-col">
        <div className="px-5 py-3.5 bg-[#3C1642] text-white flex items-center justify-between gap-3 grain-panel">
          <div>
            <div className="text-xs font-mono mono-eyebrow text-[#1DD3B0]">
              IDENTITY · KEYRING · LEARNED MEMORY
            </div>
            <h2 className="text-base font-semibold text-white mt-0.5">
              Profile, Compliance &amp; Memory Vault
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="px-2.5 py-1 rounded-[5px] border border-[#54215C] bg-[#2A0E2F] hover:border-[#1DD3B0] text-xs font-mono text-white cursor-pointer"
          >
            CLOSE
          </button>
        </div>

        <div className="px-5 py-2.5 bg-[#F4F8F8] border-b border-[#DCE6E8] flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => {
              setTab("profile");
              onClearError?.();
            }}
            className={`px-3 py-1.5 rounded-[5px] text-xs font-mono cursor-pointer transition ${
              tab === "profile"
                ? "bg-[#3C1642] text-[#1DD3B0]"
                : "bg-white border border-[#DCE6E8] text-[#3C1642]"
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
            className={`px-3 py-1.5 rounded-[5px] text-xs font-mono cursor-pointer transition ${
              tab === "credentials"
                ? "bg-[#3C1642] text-[#1DD3B0]"
                : "bg-white border border-[#DCE6E8] text-[#3C1642]"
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
            className={`px-3 py-1.5 rounded-[5px] text-xs font-mono cursor-pointer transition ${
              tab === "memory"
                ? "bg-[#3C1642] text-[#1DD3B0]"
                : "bg-white border border-[#DCE6E8] text-[#3C1642]"
            }`}
          >
            Learned Answers ({learnedAnswers.length})
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-4 text-xs">
          {errorMessage && (
            <div
              role="alert"
              className="p-2.5 rounded-[6px] border border-red-200 bg-red-50 text-red-900 font-mono"
            >
              {errorMessage}
            </div>
          )}
          {tab === "profile" && (
            <form onSubmit={handleProfileSubmit} className="space-y-4">
              {profileNotice && (
                <div className="p-2.5 rounded-[6px] border border-[#1DD3B0] bg-[#E8FAF5] text-[#086375] font-mono">
                  {profileNotice}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="prof-fullname" className="block font-mono text-[#086375] mb-1">
                    Full Name
                  </label>
                  <input
                    id="prof-fullname"
                    type="text"
                    value={draftProfile.full_name}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, full_name: e.target.value })
                    }
                    className="w-full rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] px-2.5 py-1.5 text-[#3C1642]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-email" className="block font-mono text-[#086375] mb-1">
                    Email
                  </label>
                  <input
                    id="prof-email"
                    type="email"
                    value={draftProfile.email}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, email: e.target.value })
                    }
                    className="w-full rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] px-2.5 py-1.5 text-[#3C1642]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-location" className="block font-mono text-[#086375] mb-1">
                    Location
                  </label>
                  <input
                    id="prof-location"
                    type="text"
                    value={draftProfile.location}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, location: e.target.value })
                    }
                    className="w-full rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] px-2.5 py-1.5 text-[#3C1642]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-degree" className="block font-mono text-[#086375] mb-1">
                    Degree &amp; Major
                  </label>
                  <input
                    id="prof-degree"
                    type="text"
                    value={draftProfile.degree}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, degree: e.target.value })
                    }
                    className="w-full rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] px-2.5 py-1.5 text-[#3C1642]"
                  />
                </div>
                <div>
                  <label htmlFor="prof-github" className="block font-mono text-[#086375] mb-1">
                    GitHub URL
                  </label>
                  <input
                    id="prof-github"
                    type="text"
                    value={draftProfile.github_url}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, github_url: e.target.value })
                    }
                    className="w-full rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] px-2.5 py-1.5 text-[#3C1642] font-mono"
                  />
                </div>
                <div>
                  <label htmlFor="prof-portfolio" className="block font-mono text-[#086375] mb-1">
                    Portfolio URL
                  </label>
                  <input
                    id="prof-portfolio"
                    type="text"
                    value={draftProfile.portfolio_url}
                    onChange={(e) =>
                      setDraftProfile({ ...draftProfile, portfolio_url: e.target.value })
                    }
                    className="w-full rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] px-2.5 py-1.5 text-[#3C1642] font-mono"
                  />
                </div>
              </div>

              <div className="rounded-[8px] border border-[#DCE6E8] bg-[#F4F8F8] p-3 space-y-2">
                <div className="font-mono text-[#086375] font-semibold">
                  WORK AUTHORIZATION &amp; CO-OP COMPLIANCE
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <label className="flex items-center gap-2 text-[#3C1642]">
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
                  <label className="flex items-center gap-2 text-[#3C1642]">
                    <input
                      type="checkbox"
                      checked={draftProfile.j1_eligible}
                      onChange={(e) =>
                        setDraftProfile({
                          ...draftProfile,
                          j1_eligible: e.target.checked,
                        })
                      }
                    />
                    US J-1 Student Intern Eligible
                  </label>
                  <label className="flex items-center gap-2 text-[#3C1642]">
                    <input
                      type="checkbox"
                      checked={draftProfile.enrolled_in_coop}
                      onChange={(e) =>
                        setDraftProfile({
                          ...draftProfile,
                          enrolled_in_coop: e.target.checked,
                        })
                      }
                    />
                    Enrolled in Accredited Co-op
                  </label>
                  <label className="flex items-center gap-2 text-[#3C1642]">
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
                  className="px-4 py-2 rounded-[5px] bg-[#3C1642] hover:bg-[#086375] text-white font-mono cursor-pointer transition"
                >
                  Save Profile
                </button>
              </div>
            </form>
          )}

          {tab === "credentials" && (
            <div className="space-y-4">
              <div className="p-3 rounded-[6px] border border-[#1DD3B0] bg-[#E8FAF5] text-[#086375] font-mono">
                Write-Only OS Keyring — stored passwords are never returned by FastAPI or held in
                frontend state.
              </div>
              <div className="text-[#64748B] font-mono">
                Scope <b>everything</b> = login used on any job site (and for new accounts). Scope{" "}
                <b>inbox</b> = your Gmail + an app password, so verification emails are opened
                for you.
              </div>

              {credNotice && (
                <div className="p-2.5 rounded-[6px] border border-[#086375] bg-[#F4F8F8] text-[#3C1642] font-mono">
                  {credNotice}
                </div>
              )}

              <div className="rounded-[8px] border border-[#DCE6E8] divide-y divide-[#DCE6E8]">
                {credentials.map((cred) => (
                  <div
                    key={cred.scope}
                    className="px-3 py-2 flex items-center justify-between gap-2"
                  >
                    <div>
                      <span className="font-mono font-semibold text-[#3C1642]">{cred.scope}</span>
                      <span className="text-[#64748B] ml-2 font-mono">{cred.email}</span>
                    </div>
                    <span className="px-2 py-0.5 rounded-[4px] bg-[#E8FAF5] border border-[#1DD3B0] font-mono text-[#086375]">
                      {cred.configured ? "CONFIGURED" : "UNSET"}
                    </span>
                  </div>
                ))}
              </div>

              <form
                onSubmit={handleCredSubmit}
                className="rounded-[8px] border border-[#DCE6E8] bg-[#F4F8F8] p-3.5 space-y-3"
              >
                <div className="font-mono font-semibold text-[#3C1642]">
                  ADD / ROTATE ATS CREDENTIAL
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                  <div>
                    <label htmlFor="cred-scope" className="block font-mono text-[#086375] mb-1">
                      Scope
                    </label>
                    <input
                      id="cred-scope"
                      type="text"
                      value={credScope}
                      onChange={(e) => setCredScope(e.target.value)}
                      className="w-full rounded-[5px] border border-[#DCE6E8] bg-white px-2.5 py-1.5 font-mono text-[#3C1642]"
                    />
                  </div>
                  <div>
                    <label htmlFor="cred-email" className="block font-mono text-[#086375] mb-1">
                      Account Email
                    </label>
                    <input
                      id="cred-email"
                      type="email"
                      value={credEmail}
                      onChange={(e) => setCredEmail(e.target.value)}
                      placeholder="candidate@example.com"
                      className="w-full rounded-[5px] border border-[#DCE6E8] bg-white px-2.5 py-1.5 font-mono text-[#3C1642]"
                    />
                  </div>
                  <div>
                    <label htmlFor="cred-password" className="block font-mono text-[#086375] mb-1">
                      Password
                    </label>
                    <input
                      id="cred-password"
                      type="password"
                      value={credPassword}
                      onChange={(e) => setCredPassword(e.target.value)}
                      placeholder="Write-only"
                      className="w-full rounded-[5px] border border-[#DCE6E8] bg-white px-2.5 py-1.5 font-mono text-[#3C1642]"
                    />
                  </div>
                </div>
                <div className="flex justify-end">
                  <button
                    type="submit"
                    className="px-4 py-1.5 rounded-[5px] bg-[#3C1642] hover:bg-[#086375] text-white font-mono cursor-pointer transition"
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
                className="rounded-[8px] border border-[#DCE6E8] bg-[#F4F8F8] p-3.5 space-y-2.5"
              >
                <div className="font-mono font-semibold text-[#3C1642]">
                  MEMORIZE SCREENING ANSWER
                </div>
                <input
                  type="text"
                  value={newQuestion}
                  onChange={(e) => setNewQuestion(e.target.value)}
                  placeholder="Screening question text..."
                  className="w-full rounded-[5px] border border-[#DCE6E8] bg-white px-2.5 py-1.5 text-[#3C1642]"
                />
                <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
                  <input
                    type="text"
                    value={newAnswer}
                    onChange={(e) => setNewAnswer(e.target.value)}
                    placeholder="Preferred answer..."
                    className="sm:col-span-3 rounded-[5px] border border-[#DCE6E8] bg-white px-2.5 py-1.5 text-[#3C1642]"
                  />
                  <input
                    type="text"
                    value={newScope}
                    onChange={(e) => setNewScope(e.target.value)}
                    placeholder="Scope (* or workday)"
                    className="rounded-[5px] border border-[#DCE6E8] bg-white px-2.5 py-1.5 font-mono text-[#3C1642]"
                  />
                </div>
                <div className="flex justify-end">
                  <button
                    type="submit"
                    className="px-3.5 py-1.5 rounded-[5px] bg-[#3C1642] hover:bg-[#086375] text-white font-mono cursor-pointer transition"
                  >
                    Add Answer
                  </button>
                </div>
              </form>

              <div className="rounded-[8px] border border-[#DCE6E8] divide-y divide-[#DCE6E8]">
                {learnedAnswers.map((item) => (
                  <div
                    key={item.id}
                    className="p-3 flex items-start justify-between gap-3 bg-white"
                  >
                    <div className="space-y-1 min-w-0">
                      <div className="font-medium text-[#3C1642]">{item.question_text}</div>
                      <div className="text-[#086375]">{item.answer}</div>
                      <div className="font-mono text-[#64748B]">
                        scope: {item.ats_scope} · used {item.use_count}x
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => onDeleteLearnedAnswer(item.id)}
                      className="px-2.5 py-1 rounded-[4px] border border-red-200 bg-red-50 hover:bg-red-100 text-red-900 font-mono cursor-pointer shrink-0"
                    >
                      Delete
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
