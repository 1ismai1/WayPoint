import { useState } from "react";

interface QuickLinkComposerProps {
  stagedCount: number;
  notice: string;
  stagingBusy: boolean;
  demoMode?: boolean;
  defaultResumeName: string;
  onStageUrl: (url: string) => Promise<void> | void;
}

const SAMPLE_WORKDAY_URL =
  "https://intel.wd1.myworkdayjobs.com/External/job/Firmware-Coop-2027";

const SUPPORTED_BADGES = ["WORKDAY", "iCIMS", "GREENHOUSE", "LEVER", "ASHBY", "TESLA"];

export function QuickLinkComposer({
  stagedCount,
  notice,
  stagingBusy,
  demoMode = false,
  defaultResumeName,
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
      className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] shadow-card overflow-hidden"
    >
      <div className="hero-wash px-4 py-3 text-white flex flex-wrap items-center justify-between gap-2">
        <div>
          <span className="text-xs wp-mono mono-eyebrow text-white/85">
            [+] QUICK LINK COMPOSER · DIRECT CDP STAGING
          </span>
          <h2 className="wp-display text-lg font-semibold text-white mt-0.5">
            Where should we apply?
          </h2>
        </div>
        <span className="text-xs wp-mono px-2.5 py-1 rounded-[var(--wp-r-sm)] bg-white/15 border border-white/25 text-white">
          {notice ? notice : `${stagedCount} staged · 0 cloud leaks`}
        </span>
      </div>

      <div className="p-3 sm:p-3.5 flex flex-col sm:flex-row sm:items-center gap-2.5 border-b border-[var(--wp-border)] bg-[var(--wp-surface)]">
        <div className="flex items-center gap-2 flex-1 min-w-0 px-2.5 py-1.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)]">
          <span className="px-2 py-0.5 rounded-full bg-[var(--wp-stone)] text-xs wp-mono text-[var(--wp-smoke)] shrink-0">
            URL
          </span>
          <input
            id="composer-input"
            type="text"
            value={urlInput}
            onChange={(e) => setUrlInput(e.target.value)}
            placeholder="Paste a Workday, iCIMS, Greenhouse, Lever, or Tesla job URL..."
            className="w-full min-w-0 bg-transparent text-xs text-[var(--wp-ink)] placeholder-[var(--wp-muted)] focus:outline-none wp-mono"
          />
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {demoMode && (
            <button
              type="button"
              onClick={() => setUrlInput(SAMPLE_WORKDAY_URL)}
              className="tactile-btn px-2.5 py-2 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] hover:border-[var(--wp-brand)] text-xs wp-mono text-[var(--wp-smoke)] cursor-pointer"
            >
              Try Workday URL
            </button>
          )}
          <button
            type="submit"
            disabled={stagingBusy}
            className="tactile-btn px-4 py-2 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white text-xs wp-mono font-semibold cursor-pointer"
          >
            {stagingBusy ? "SCORING..." : "ANALYZE & STAGE ->"}
          </button>
        </div>
      </div>

      <div className="px-3.5 py-2 bg-[var(--wp-stone)] flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="px-2 py-0.5 rounded-full bg-[var(--wp-surface)] border border-[var(--wp-border-strong)] wp-mono text-[var(--wp-ink)] font-medium">
            {defaultResumeName}
          </span>
          {SUPPORTED_BADGES.map((badge) => (
            <span
              key={badge}
              className="px-1.5 py-0.5 rounded-full bg-[var(--wp-surface)] border border-[var(--wp-border)] wp-mono text-[var(--wp-smoke)]"
            >
              {badge}
            </span>
          ))}
        </div>
        <span className="text-xs wp-mono text-[var(--wp-done)] font-medium">
          Redirect-unwrapping enabled
        </span>
      </div>
    </form>
  );
}
