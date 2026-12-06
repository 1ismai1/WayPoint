import type { DaemonStatus, Job } from "../types";

interface ScoutRulesViewProps {
  jobs: Job[];
  daemonStatus: DaemonStatus;
  scanBusy: boolean;
  scanNotice: string;
  onToggleAutopilot: () => void;
  onSetLiveMode: (live: boolean) => void;
  onToggleJobSpy: () => void;
  onScanNow: () => void;
}

const PORTAL_GRID = [
  { name: "Workday", sub: "*.myworkdayjobs.com", live: true },
  { name: "Greenhouse", sub: "boards.greenhouse.io", live: true },
  { name: "Lever", sub: "jobs.lever.co", live: true },
  { name: "Ashby", sub: "jobs.ashbyhq.com", live: true },
  { name: "AMD iCIMS", sub: "careers.amd.com", live: true },
  { name: "Tesla Portal", sub: "tesla.com/careers", live: true },
  { name: "SmartRecruiters", sub: "Queued Phase 2", live: false },
  { name: "Jobvite", sub: "Queued Phase 2", live: false },
  { name: "Phenom", sub: "Queued Phase 2", live: false },
];

export function ScoutRulesView({
  jobs,
  daemonStatus,
  scanBusy,
  scanNotice,
  onToggleAutopilot,
  onSetLiveMode,
  onToggleJobSpy,
  onScanNow,
}: ScoutRulesViewProps) {
  const rejectedJobs = jobs.filter((j) => j.status === "REJECTED");

  return (
    <div className="space-y-4">
      <div className="rounded-[10px] border border-[#DCE6E8] bg-white p-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-0.5">
          <div className="text-xs font-mono mono-eyebrow text-[#086375] font-semibold">
            [03] AUTOPILOT DAEMON &amp; VRAM-BATCHED WORKER
          </div>
          <div className="text-xs font-mono text-[#3C1642]">
            {scanNotice || daemonStatus.status_message || "Idle · 45m ±10m jitter"}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onToggleAutopilot}
            className={`px-3 py-1.5 rounded-[5px] border text-xs font-mono cursor-pointer transition ${
              daemonStatus.autopilot_enabled
                ? "bg-[#3C1642] text-[#1DD3B0] border-[#3C1642]"
                : "bg-[#F4F8F8] text-[#3C1642] border-[#DCE6E8]"
            }`}
          >
            Autopilot: {daemonStatus.autopilot_enabled ? "ON" : "OFF"}
          </button>

          <button
            type="button"
            onClick={() => onSetLiveMode(!daemonStatus.live_mode)}
            className="px-3 py-1.5 rounded-[5px] border border-[#DCE6E8] bg-[#F4F8F8] hover:border-[#086375] text-xs font-mono text-[#086375] cursor-pointer transition"
          >
            Mode: {daemonStatus.live_mode ? "LIVE" : "AFK"}
          </button>

          <button
            type="button"
            onClick={onToggleJobSpy}
            className={`px-3 py-1.5 rounded-[5px] border text-xs font-mono cursor-pointer transition ${
              daemonStatus.jobspy_enabled
                ? "bg-[#086375] text-white border-[#1DD3B0]"
                : "bg-[#F4F8F8] text-[#3C1642] border-[#DCE6E8]"
            }`}
          >
            JobSpy: {daemonStatus.jobspy_enabled ? "ON" : "OFF"}
          </button>

          <button
            type="button"
            onClick={onScanNow}
            disabled={scanBusy}
            className="px-3.5 py-1.5 rounded-[5px] bg-[#1DD3B0] hover:bg-[#086375] hover:text-white disabled:opacity-60 text-[#3C1642] font-semibold text-xs font-mono cursor-pointer transition"
          >
            {scanBusy ? "SCANNING..." : "SCAN NOW"}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-6 rounded-[10px] border border-[#DCE6E8] bg-white overflow-hidden">
          <div className="px-4 py-2.5 bg-[#3C1642] text-white flex items-center justify-between grain-panel">
            <span className="text-xs font-mono mono-eyebrow text-[#1DD3B0]">
              [03] SUPPORTED PORTALS (portals.yml)
            </span>
            <span className="text-xs font-mono text-white/80">scan.mjs · 45m ±10m</span>
          </div>

          <div className="p-4 grid grid-cols-1 sm:grid-cols-3 gap-2.5">
            {PORTAL_GRID.map((p) => (
              <div
                key={p.name}
                className={`p-3 rounded-[8px] bg-white ${
                  p.live
                    ? "border-[1.5px] border-[#086375]"
                    : "border border-[#DCE6E8] opacity-70"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span
                    className={`text-xs font-semibold ${
                      p.live ? "text-[#3C1642]" : "text-[#64748B]"
                    }`}
                  >
                    {p.name}
                  </span>
                  <span
                    className={`px-1.5 py-0.5 rounded-[4px] font-mono text-xs ${
                      p.live
                        ? "bg-[#3C1642] text-[#1DD3B0]"
                        : "bg-[#F4F8F8] text-[#64748B]"
                    }`}
                  >
                    {p.live ? "LIVE" : "NEXT"}
                  </span>
                </div>
                <div
                  className={`text-xs font-mono mt-1 truncate ${
                    p.live ? "text-[#086375]" : "text-[#94A3B8]"
                  }`}
                >
                  {p.sub}
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="lg:col-span-6 rounded-[10px] border border-[#DCE6E8] bg-white overflow-hidden">
          <div className="px-4 py-2.5 bg-[#3C1642] text-white flex items-center justify-between grain-panel">
            <span className="text-xs font-mono mono-eyebrow text-[#1DD3B0]">
              [03] PURE OLLAMA &amp; DEALBREAKERS
            </span>
            <span className="text-xs font-mono text-white/80">OLLAMA_KEEP_ALIVE=5m</span>
          </div>

          <div className="p-4 space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
              <div className="p-3 rounded-[8px] border border-[#DCE6E8] bg-[#F4F8F8]">
                <div className="font-mono font-semibold text-[#3C1642]">
                  Qwen4-35B-A3B (UD-Q3_K_XL)
                </div>
                <div className="text-[#086375] mt-0.5">Fit Scoring &amp; Q&amp;A Drafting</div>
              </div>
              <div className="p-3 rounded-[8px] border border-[#DCE6E8] bg-[#F4F8F8]">
                <div className="font-mono font-semibold text-[#3C1642]">qwen3:8b (temp 0.0)</div>
                <div className="text-[#086375] mt-0.5">Tier 2 browser-use Actions</div>
              </div>
            </div>

            <div className="p-3 rounded-[8px] border border-[#DCE6E8] bg-white text-xs text-[#3C1642] space-y-1">
              <div className="font-mono text-[#086375] font-semibold">HARD GATEKEEPER RULES</div>
              <div>• Term Length: 4-month or 8-month ONLY (12/16-mo auto-rejected)</div>
              <div>• Blocklist: Defense &amp; military contractors rejected before scoring</div>
            </div>

            <div className="space-y-2">
              {rejectedJobs.map((rj) => (
                <div
                  key={rj.id}
                  className="p-2.5 rounded-[6px] border border-red-200 bg-red-50 text-red-900 flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <span className="font-semibold">
                    {rj.company} — {rj.title}
                  </span>
                  <span className="font-mono">
                    {rj.dealbreaker_reason || "REJECTED: Gatekeeper dealbreaker"}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
