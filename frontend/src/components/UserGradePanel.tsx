import { useEffect, useState } from "react";
import type { Job } from "../types";

interface UserGradePanelProps {
  job: Job;
  demoMode?: boolean;
  onSave: (jobId: number, grade: number | null, note: string) => Promise<void> | void;
  onRegrade?: (jobId: number) => Promise<{ started: boolean; busy: boolean } | void>;
}

/** Your own 0-100 grade for a job. Saved grades become examples the AI grades against. */
export function UserGradePanel({
  job,
  demoMode = false,
  onSave,
  onRegrade,
}: UserGradePanelProps) {
  const [grade, setGrade] = useState<string>(job.user_fit_score?.toString() ?? "");
  const [note, setNote] = useState<string>(job.user_grade_note ?? "");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [regrade, setRegrade] = useState<string | null>(null);

  async function handleRegrade() {
    if (demoMode) {
      setRegrade("DEMO MODE");
      return;
    }
    if (!onRegrade) return;
    try {
      const res = await onRegrade(job.id);
      if (res && "started" in res) {
        setRegrade(res.started ? "RE-GRADING..." : "BUSY, TRY LATER");
      } else {
        setRegrade("RE-GRADING...");
      }
    } catch {
      setRegrade("FAILED");
    }
  }

  useEffect(() => {
    setGrade(job.user_fit_score?.toString() ?? "");
    setNote(job.user_grade_note ?? "");
    setSaved(false);
    setRegrade(null);
  }, [job.id, job.fit_score, job.user_fit_score, job.user_grade_note]);

  const parsed = grade.trim() === "" ? null : Number(grade);
  const valid = parsed === null || (Number.isInteger(parsed) && parsed >= 0 && parsed <= 100);
  const gap =
    parsed !== null && valid && job.fit_score != null ? parsed - job.fit_score : null;

  async function handleSave() {
    if (!valid) return;
    setSaving(true);
    try {
      await onSave(job.id, parsed, note);
      setSaved(true);
    } catch {
      // The app shows the error notice.
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label htmlFor="user-grade" className="text-xs wp-mono font-semibold text-[var(--wp-ink)]">
          YOUR GRADE (0-100)
        </label>
        <span className="text-xs wp-mono text-[var(--wp-smoke)]">
          AI: <strong className="text-[var(--wp-brand)]">{job.fit_score ?? "-"}</strong>
          {gap !== null && ` · you are ${gap >= 0 ? "+" : ""}${gap}`}
          <button
            type="button"
            onClick={handleRegrade}
            className="ml-2 underline cursor-pointer text-[var(--wp-brand)] hover:text-[var(--wp-brand-deep)]"
            title="Ask the AI to grade this job again"
          >
            {regrade ?? "RE-GRADE"}
          </button>
        </span>
      </div>
      <div className="flex flex-col sm:flex-row gap-2">
        <input
          id="user-grade"
          type="number"
          min={0}
          max={100}
          value={grade}
          onChange={(e) => {
            setGrade(e.target.value);
            setSaved(false);
          }}
          placeholder="e.g. 85"
          className="w-24 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 text-sm wp-mono text-[var(--wp-ink)] focus:border-[var(--wp-brand)] focus:outline-none"
        />
        <input
          aria-label="Why this grade"
          type="text"
          value={note}
          onChange={(e) => {
            setNote(e.target.value);
            setSaved(false);
          }}
          placeholder="Why? e.g. great STM32 match but needs US citizenship"
          className="flex-1 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] px-2.5 py-1.5 text-sm text-[var(--wp-ink)] focus:border-[var(--wp-brand)] focus:outline-none"
        />
        <button
          type="button"
          onClick={handleSave}
          disabled={!valid || saving}
          className="tactile-btn px-3.5 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white text-xs wp-mono font-semibold disabled:opacity-50 cursor-pointer"
        >
          {saving ? "SAVING..." : saved ? "SAVED" : "SAVE GRADE"}
        </button>
      </div>
      <p className="text-xs text-[var(--wp-muted)]">
        {valid
          ? "Your recent grades are shown to the AI as examples. Under 50 rejects the job."
          : "Enter a whole number from 0 to 100."}
      </p>
    </div>
  );
}
