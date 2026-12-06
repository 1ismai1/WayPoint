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
    // The sample URL is a Demo Mode convenience only; never stage it for real.
    const target = urlInput.trim() || (demoMode ? SAMPLE_WORKDAY_URL : "");
    if (!target) return;
    await onStageUrl(target);
    setUrlInput("");
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="rounded-[10px] border border-[#3C1642]/25 bg-white shadow-focal overflow-hidden"
    >
      <div className="px-3.5 py-2 bg-[#3C1642] text-white flex flex-wrap items-center justify-between gap-2 grain-panel">
        <span className="text-xs font-mono mono-eyebrow text-[#1DD3B0]">
          [+] QUICK LINK COMPOSER · DIRECT CDP STAGING
        </span>
        <span className="text-xs font-mono text-white/80">
          {notice ? notice : `${stagedCount} staged · 0 cloud calls`}
        </span>
      </div>

      <div className="p-3 sm:p-3.5 flex flex-col sm:flex-row sm:items-center gap-2.5 border-b border-[#DCE6E8]">
        <div className="flex items-center gap-2 flex-1 min-w-0">
          <span className="px-2 py-1 rounded-[4px] bg-[#F4F8F8] border border-[#DCE6E8] text-xs font-mono text-[#086375] shrink-0">
            URL
          </span>
          <input
            id="composer-input"
            type="text"
            value={urlInput}
            onChange={(e) => setUrlInput(e.target.value)}
            placeholder="Paste a Workday, iCIMS, Greenhouse, Lever, or Tesla job URL..."
            className="w-full min-w-0 bg-transparent text-xs text-[#3C1642] placeholder-[#64748B] focus:outline-none font-mono"
          />
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => setUrlInput(SAMPLE_WORKDAY_URL)}
            className="px-2.5 py-1.5 rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] hover:border-[#086375] text-xs font-mono text-[#086375] cursor-pointer transition"
          >
            Try Workday URL
          </button>
          <button
            type="submit"
            disabled={stagingBusy}
            className="px-3.5 py-1.5 rounded-[5px] bg-[#3C1642] hover:bg-[#086375] disabled:opacity-60 text-white text-xs font-mono cursor-pointer transition"
          >
            {stagingBusy ? "SCORING..." : "ANALYZE & STAGE ->"}
          </button>
        </div>
      </div>

      <div className="px-3.5 py-2 bg-[#F4F8F8] flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <span className="px-2 py-0.5 rounded-[4px] bg-white border border-[#1DD3B0] font-mono text-[#3C1642]">
            {defaultResumeName}
          </span>
          {SUPPORTED_BADGES.map((badge) => (
            <span
              key={badge}
              className="px-1.5 py-0.5 rounded-[4px] bg-white border border-[#DCE6E8] font-mono text-[#086375]"
            >
              {badge}
            </span>
          ))}
        </div>
        <span className="text-xs font-mono text-[#086375]">Redirect-unwrapping enabled</span>
      </div>
    </form>
  );
}
