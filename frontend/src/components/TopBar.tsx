import { useEffect, useRef, useState } from "react";
import type { TelemetrySnapshot, WorkspaceView } from "../types";
import type { Job } from "../types";
import { JobSearch } from "./JobSearch";
import { formatEta } from "./TelemetryDrawer";

interface TopBarProps {
  activeView: WorkspaceView;
  demoMode: boolean;
  backendReachable: boolean;
  sseConnected?: boolean;
  autopilotEnabled: boolean;
  liveMode: boolean;
  darkTheme: boolean;
  telemetry: TelemetrySnapshot | null;
  telemetryDrawerOpen: boolean;
  jobs: Job[];
  onOpenJob: (jobId: number) => void;
  onToggleTelemetryDrawer: () => void;
  onToggleDarkTheme: () => void;
  onToggleAutopilot: () => void;
  onStopAll: () => Promise<{ stopped: string[] } | void> | void;
}

export function TopBar({
  activeView,
  demoMode,
  backendReachable,
  sseConnected = true,
  autopilotEnabled,
  liveMode,
  darkTheme,
  telemetry,
  telemetryDrawerOpen,
  jobs,
  onOpenJob,
  onToggleTelemetryDrawer,
  onToggleDarkTheme,
  onToggleAutopilot,
  onStopAll,
}: TopBarProps) {
  const viewTitle =
    activeView === "queue" ? "Review queue" : activeView === "kanban" ? "Pipeline" : "Scout & rules";

  const [stopMsg, setStopMsg] = useState<string | null>(null);
  const stopTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (stopTimerRef.current !== null) {
        window.clearTimeout(stopTimerRef.current);
      }
    };
  }, []);

  const onStop = async () => {
    try {
      const res = await onStopAll();
      if (res && "stopped" in res) {
        setStopMsg(res.stopped.length ? "Stopped" : "Nothing running");
      } else {
        setStopMsg("Stopped");
      }
    } catch {
      setStopMsg("Stop failed");
    }
    if (stopTimerRef.current !== null) {
      window.clearTimeout(stopTimerRef.current);
    }
    stopTimerRef.current = window.setTimeout(() => setStopMsg(null), 3000);
  };

  let pillLabel = "Idle";
  let pillBusy = false;
  if (telemetry?.fill.running) {
    pillBusy = true;
    pillLabel = `Filling ${telemetry.fill.company || `Job #${telemetry.fill.job_id}`} · ${telemetry.fill.stage || "running"}`;
  } else if (telemetry?.grading.running) {
    pillBusy = true;
    const eta = formatEta(telemetry.grading.eta_seconds);
    pillLabel = `Grading ${telemetry.grading.done}/${telemetry.grading.total}${eta !== "--" ? ` · ${eta}` : ""}`;
  } else if (telemetry?.scout.running) {
    pillBusy = true;
    pillLabel = `Scanning · ${telemetry.scout.total_found} found`;
  }

  const connection = demoMode
    ? { label: "Demo data", color: "var(--wp-brand)" }
    : backendReachable && sseConnected
    ? { label: "Connected", color: "var(--wp-done)" }
    : backendReachable
    ? { label: "Reconnecting", color: "var(--wp-warn)" }
    : { label: "Connecting", color: "var(--wp-muted)" };

  return (
    <header className="px-4 sm:px-6 pt-6 pb-2 flex flex-wrap items-center justify-between gap-4 text-[var(--wp-ink)]">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 min-w-0">
        <h1 className="wp-page-title text-[var(--wp-ink)]">{viewTitle}</h1>
        <span className="flex items-center gap-1.5 text-xs text-[var(--wp-muted)]">
          <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: connection.color }} />
          {connection.label}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <JobSearch jobs={jobs} onOpenJob={onOpenJob} />
        <button
          type="button"
          onClick={onToggleTelemetryDrawer}
          aria-expanded={telemetryDrawerOpen}
          title="Live trace: what the AI is doing right now, its progress and speed"
          className={`tactile-btn px-3.5 py-2 rounded-full text-xs flex items-center gap-2 cursor-pointer border ${
            pillBusy
              ? "bg-[var(--wp-brand-mist)] border-transparent text-[var(--wp-brand)] font-semibold"
              : "bg-transparent border-[var(--wp-border)] text-[var(--wp-smoke)] hover:text-[var(--wp-ink)]"
          }`}
        >
          <span
            className={`w-2 h-2 rounded-full ${pillBusy ? "live-dot" : ""}`}
            style={{ backgroundColor: pillBusy ? "var(--wp-brand)" : "var(--wp-done)" }}
          />
          <span>{pillLabel}</span>
          <span className="text-[var(--wp-muted)]">·</span>
          <span className={pillBusy ? "" : "text-[var(--wp-ink)]"}>
            {telemetryDrawerOpen ? "Hide trace" : "Live trace"}
          </span>
        </button>

        <button
          type="button"
          onClick={onToggleAutopilot}
          role="switch"
          aria-checked={autopilotEnabled}
          title={
            autopilotEnabled
              ? `Autopilot is on: scans every ~45 min${liveMode ? " and fills forms" : ", scoring only"}`
              : "Autopilot is off"
          }
          className="tactile-btn px-3.5 py-2 rounded-full border border-[var(--wp-border)] bg-transparent hover:text-[var(--wp-ink)] text-xs text-[var(--wp-smoke)] flex items-center gap-2 cursor-pointer"
        >
          <span>Autopilot</span>
          <span className="wp-switch" data-on={autopilotEnabled ? "true" : "false"} aria-hidden="true" />
        </button>

        <button
          type="button"
          onClick={onStop}
          title="Stop whatever is running: auto-fill, scan or grading"
          className="tactile-btn px-3.5 py-2 rounded-full border border-[var(--wp-border)] bg-transparent text-[var(--wp-smoke)] text-xs font-medium cursor-pointer hover:bg-[var(--wp-danger)] hover:border-[var(--wp-danger)] hover:text-white"
        >
          {stopMsg ?? "Stop"}
        </button>

        <button
          type="button"
          onClick={onToggleDarkTheme}
          title={darkTheme ? "Switch to the light theme (Dawn)" : "Switch to the dark theme (Eclipse)"}
          aria-label={darkTheme ? "Switch to light theme" : "Switch to dark theme"}
          className="tactile-btn w-9 h-9 rounded-full border border-[var(--wp-border)] bg-transparent hover:border-[var(--wp-brand)] cursor-pointer flex items-center justify-center"
        >
          <span className="wp-eclipse" style={{ width: 14, height: 14 }} aria-hidden="true" />
        </button>
      </div>
    </header>
  );
}
