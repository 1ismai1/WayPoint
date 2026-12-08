import { useState } from "react";

interface QuickLinkComposerProps {
  notice: string;
  stagingBusy: boolean;
  demoMode?: boolean;
  onStageUrl: (url: string) => Promise<void> | void;
}

const SAMPLE_WORKDAY_URL =
  "https://intel.wd1.myworkdayjobs.com/External/job/Firmware-Coop-2027";

export function QuickLinkComposer({
  notice,
  stagingBusy,
  demoMode = false,
  onStageUrl,
}: QuickLinkComposerProps) {
  const [urlInput, setUrlInput] = useState("");

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const target = urlInput.trim() || (demoMode ? SAMPLE_WORKDAY_URL : "");
    if (!target) return;
    await onStageUrl(target);
    setUrlInput("");
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] shadow-card px-4 sm:px-5 py-4 space-y-3"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="wp-section-title">Add a job</h2>
        {notice && <span className="text-xs text-[var(--wp-smoke)]">{notice}</span>}
      </div>

      <div className="flex flex-col sm:flex-row sm:items-center gap-2.5">
        <input
          id="composer-input"
          type="text"
          value={urlInput}
          onChange={(e) => setUrlInput(e.target.value)}
          aria-label="Job posting URL"
          placeholder="Paste a Workday, iCIMS, Greenhouse, Lever, Ashby or Tesla job link"
          className="flex-1 min-w-0 px-3.5 py-2.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] text-sm text-[var(--wp-ink)] placeholder-[var(--wp-muted)] focus:border-[var(--wp-brand)] focus:outline-none"
        />

        <div className="flex items-center gap-2 shrink-0">
          {demoMode && (
            <button
              type="button"
              onClick={() => setUrlInput(SAMPLE_WORKDAY_URL)}
              className="tactile-btn px-3 py-2.5 rounded-[var(--wp-r-sm)] text-sm text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] cursor-pointer"
            >
              Try a sample
            </button>
          )}
          <button
            type="submit"
            disabled={stagingBusy}
            className="tactile-btn px-4 py-2.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white text-sm font-semibold cursor-pointer"
          >
            {stagingBusy ? "Scoring…" : "Score & add"}
          </button>
        </div>
      </div>
    </form>
  );
}
