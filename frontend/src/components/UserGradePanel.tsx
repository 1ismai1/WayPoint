import { useEffect, useState } from "react";
import type { Job } from "../types";

interface UserGradePanelProps {
  job: Job;
  onSave: (jobId: number, grade: number | null, note: string) => Promise<void> | void;
}

/** Your own 0-100 grade for a job. Saved grades become examples the AI grades against. */
export function UserGradePanel({ job, onSave }: UserGradePanelProps) {
  const [grade, setGrade] = useState<string>(job.user_fit_score?.toString() ?? "");
  const [note, setNote] = useState<string>(job.user_grade_note ?? "");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    setGrade(job.user_fit_score?.toString() ?? "");
    setNote(job.user_grade_note ?? "");
    setSaved(false);
  }, [job.id, job.user_fit_score, job.user_grade_note]);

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
    <div className="rounded-[8px] border border-[#DCE6E8] bg-white p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label htmlFor="user-grade" className="text-xs font-mono font-semibold text-[#3C1642]">
          YOUR GRADE (0-100)
        </label>
        <span className="text-xs font-mono text-[#086375]">
          AI: {job.fit_score ?? "-"}
          {gap !== null && ` · you are ${gap >= 0 ? "+" : ""}${gap}`}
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
          className="w-24 rounded-[5px] border border-[#DCE6E8] px-2 py-1 text-sm font-mono text-[#3C1642] focus:border-[#086375] focus:outline-none"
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
          className="flex-1 rounded-[5px] border border-[#DCE6E8] px-2 py-1 text-sm text-[#3C1642] focus:border-[#086375] focus:outline-none"
        />
        <button
          type="button"
          onClick={handleSave}
          disabled={!valid || saving}
          className="px-3 py-1 rounded-[5px] bg-[#3C1642] text-white text-xs font-mono font-semibold disabled:opacity-50"
        >
          {saving ? "SAVING..." : saved ? "SAVED" : "SAVE GRADE"}
        </button>
      </div>
      <p className="text-xs text-[#475569]">
        {valid
          ? "Your recent grades are shown to the AI as examples, so its scores drift toward yours."
          : "Enter a whole number from 0 to 100."}
      </p>
    </div>
  );
}
