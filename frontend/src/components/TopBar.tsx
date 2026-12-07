import { useState } from "react";
import { apiClient } from "../api/client";
import type { WorkspaceView } from "../types";

interface TopBarProps {
  activeView: WorkspaceView;
  demoMode: boolean;
  backendReachable: boolean;
  autopilotEnabled: boolean;
  liveMode: boolean;
  onToggleAutopilot: () => void;
  onSetLiveMode: (live: boolean) => void;
}

export function TopBar({
  activeView,
  demoMode,
  backendReachable,
  autopilotEnabled,
  liveMode,
  onToggleAutopilot,
  onSetLiveMode,
}: TopBarProps) {
  const viewTitle =
    activeView === "queue"
      ? "[01] Review Queue"
      : activeView === "kanban"
      ? "[02] Pipeline Kanban"
      : "[03] Scout & Rules";

  const [stopMsg, setStopMsg] = useState<string | null>(null);
  const onStop = async () => {
    try {
      const res = await apiClient.stopAll();
      setStopMsg(res.stopped.length ? "STOPPED" : "NOTHING RUNNING");
    } catch {
      setStopMsg("STOP FAILED");
    }
    window.setTimeout(() => setStopMsg(null), 3000);
  };

  return (
    <header className="bg-[#3C1642] border-b border-[#2A0E2F] px-4 sm:px-6 py-3.5 flex flex-wrap items-center justify-between gap-3 text-white grain-panel">
      <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
        <span className="text-[#1DD3B0]">CareerOps</span>
        <span className="text-white/50">&gt;</span>
        <span className="text-white font-semibold">{viewTitle}</span>
        {demoMode ? (
          <span className="ml-1 px-2 py-0.5 rounded-[4px] bg-[#086375] border border-[#1DD3B0] text-white text-xs font-mono">
            PORTFOLIO DEMO
          </span>
        ) : (
          <span className="ml-1 px-2 py-0.5 rounded-[4px] bg-[#2A0E2F] border border-[#1DD3B0]/60 text-[#1DD3B0] text-xs font-mono">
            {backendReachable ? "FASTAPI LIVE" : "CONNECTING"}
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2.5">
        <button
          type="button"
          onClick={onStop}
          title="Stop whatever is running: auto-fill, scan or grading"
          className="px-3 py-1.5 rounded-[5px] border border-[#F25F5C] bg-[#2A0E2F] text-[#F25F5C] text-xs font-mono font-semibold cursor-pointer transition hover:bg-[#F25F5C] hover:text-white"
        >
          {stopMsg ?? "■ STOP"}
        </button>
        <button
          type="button"
          onClick={onToggleAutopilot}
          className={`px-3 py-1.5 rounded-[5px] border text-xs font-mono flex items-center gap-2 cursor-pointer transition ${
            autopilotEnabled
              ? "bg-[#086375] text-white border-[#1DD3B0]"
              : "bg-[#2A0E2F] text-white/75 border-[#54215C]"
          }`}
        >
          <span
            className={`w-2 h-2 rounded-full ${
              autopilotEnabled ? "bg-[#1DD3B0]" : "bg-white/40"
            }`}
          />
          <span>AUTOPILOT: {autopilotEnabled ? "ON" : "OFF"}</span>
        </button>

        <div className="inline-flex rounded-[5px] border border-[#54215C] bg-[#2A0E2F] p-0.5">
          <button
            type="button"
            onClick={() => onSetLiveMode(true)}
            className={`px-2.5 py-1 rounded-[4px] text-xs font-mono cursor-pointer transition ${
              liveMode ? "bg-[#1DD3B0] text-[#3C1642] font-semibold" : "text-white/75"
            }`}
          >
            LIVE
          </button>
          <button
            type="button"
            onClick={() => onSetLiveMode(false)}
            className={`px-2.5 py-1 rounded-[4px] text-xs font-mono cursor-pointer transition ${
              !liveMode ? "bg-[#1DD3B0] text-[#3C1642] font-semibold" : "text-white/75"
            }`}
          >
            AFK
          </button>
        </div>
      </div>
    </header>
  );
}
