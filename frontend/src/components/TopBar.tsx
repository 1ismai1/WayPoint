import { useEffect, useRef, useState } from "react";
import type { TelemetrySnapshot, WorkspaceView } from "../types";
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
  onToggleTelemetryDrawer: () => void;
  onToggleDarkTheme: () => void;
  onToggleAutopilot: () => void;
  onSetLiveMode: (live: boolean) => void;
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
  onToggleTelemetryDrawer,
  onToggleDarkTheme,
  onToggleAutopilot,
  onSetLiveMode,
  onStopAll,
}: TopBarProps) {
  const [viewCode, viewTitle] =
    activeView === "queue"
      ? ["01", "Review Queue"]
      : activeView === "kanban"
      ? ["02", "Pipeline Kanban"]
      : ["03", "Scout & Rules"];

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
        setStopMsg(res.stopped.length ? "STOPPED" : "NOTHING RUNNING");
      } else {
        setStopMsg("STOPPED");
      }
    } catch {
      setStopMsg("STOP FAILED");
    }
    if (stopTimerRef.current !== null) {
      window.clearTimeout(stopTimerRef.current);
    }
    stopTimerRef.current = window.setTimeout(() => setStopMsg(null), 3000);
  };

  let pillLabel = "Idle · Live Trace";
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

  return (
    <header className="px-4 sm:px-6 pt-5 pb-2 flex flex-wrap items-end justify-between gap-4 text-[var(--wp-ink)]">
      <div className="flex flex-col gap-2.5 min-w-0">
        <div className="flex items-center gap-2 text-[11px] mono-eyebrow text-[var(--wp-muted)]">
          <span className="text-[var(--wp-brand)]">WayPoint</span>
          <span>·</span>
          <span>{viewCode}</span>
        </div>
      <div className="flex flex-wrap items-center gap-2 text-xs wp-mono">
        <h1 className="wp-page-title text-[var(--wp-ink)] mr-2">{viewTitle}</h1>
        {demoMode ? (
          <span className="ml-1 px-3 py-1 rounded-full bg-[var(--wp-brand-mist)] text-[var(--wp-brand)] text-[11px] wp-mono font-semibold tracking-wider">
            PORTFOLIO DEMO
          </span>
        ) : (
          <span
            className={`ml-1 px-3 py-1 rounded-full border text-[11px] wp-mono font-semibold tracking-wider ${
              backendReachable && sseConnected
                ? "bg-[var(--wp-done-mist)] border-[var(--wp-border-strong)] text-[var(--wp-done)]"
                : backendReachable
                ? "bg-[var(--wp-warn-mist)] border-[var(--wp-border-strong)] text-[var(--wp-warn)]"
                : "bg-[var(--wp-stone)] border-[var(--wp-border)] text-[var(--wp-muted)]"
            }`}
          >
            {backendReachable
              ? sseConnected
                ? "FASTAPI LIVE"
                : "RECONNECTING"
              : "CONNECTING"}
          </span>
        )}

        <button
          type="button"
          onClick={onToggleTelemetryDrawer}
          aria-expanded={telemetryDrawerOpen}
          className={`tactile-btn ml-1 px-3 py-1 rounded-full border text-xs wp-mono flex items-center gap-2 cursor-pointer ${
            pillBusy
              ? "bg-[var(--wp-brand-mist)] border-[var(--wp-brand)]/40 text-[var(--wp-brand)] font-semibold"
              : "bg-[var(--wp-surface)] border-[var(--wp-border)] text-[var(--wp-smoke)] hover:border-[var(--wp-brand)]"
          }`}
        >
          <span
            className={`w-2 h-2 rounded-full ${pillBusy ? "live-dot" : ""}`}
            style={{ backgroundColor: pillBusy ? "var(--wp-brand)" : "var(--wp-done)" }}
          />
          <span>{pillLabel}</span>
          <span className="text-[var(--wp-brand)] font-semibold">{telemetryDrawerOpen ? "Hide" : "Trace"}</span>
        </button>
      </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onToggleDarkTheme}
          title="Switch between Dawn (light) and Eclipse (dark)"
          className="tactile-btn px-3.5 py-2 rounded-full border border-[var(--wp-border)] bg-[var(--wp-surface)] hover:border-[var(--wp-brand)] text-xs wp-mono text-[var(--wp-smoke)] cursor-pointer flex items-center gap-2"
        >
          <span className="wp-eclipse" style={{ width: 12, height: 12 }} aria-hidden="true" />
          {darkTheme ? "Dawn" : "Eclipse"}
        </button>

        <button
          type="button"
          onClick={onStop}
          title="Stop whatever is running: auto-fill, scan or grading"
          className="tactile-btn px-3.5 py-2 rounded-full border border-[var(--wp-danger)]/40 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] text-xs wp-mono font-semibold cursor-pointer hover:bg-[var(--wp-danger)] hover:text-white"
        >
          {stopMsg ?? "■ STOP"}
        </button>

        <button
          type="button"
          onClick={onToggleAutopilot}
          className={`tactile-btn px-3.5 py-2 rounded-full border text-xs wp-mono flex items-center gap-2 cursor-pointer ${
            autopilotEnabled
              ? "bg-[var(--wp-done-mist)] text-[var(--wp-done)] border-[var(--wp-done)]/40 font-semibold"
              : "bg-[var(--wp-stone)] text-[var(--wp-smoke)] border-[var(--wp-border)]"
          }`}
        >
          <span
            className="w-2 h-2 rounded-full"
            style={{ backgroundColor: autopilotEnabled ? "var(--wp-done)" : "var(--wp-muted)" }}
          />
          <span>AUTOPILOT: {autopilotEnabled ? "ON" : "OFF"}</span>
        </button>

        <div className="inline-flex rounded-full border border-[var(--wp-border)] bg-[var(--wp-surface)] p-1">
          <button
            type="button"
            onClick={() => onSetLiveMode(true)}
            className={`px-3 py-1 rounded-full text-xs wp-mono cursor-pointer transition ${
              liveMode
                ? "wp-pill-active font-semibold"
                : "text-[var(--wp-muted)]"
            }`}
          >
            LIVE
          </button>
          <button
            type="button"
            onClick={() => onSetLiveMode(false)}
            className={`px-3 py-1 rounded-full text-xs wp-mono cursor-pointer transition ${
              !liveMode
                ? "wp-pill-active font-semibold"
                : "text-[var(--wp-muted)]"
            }`}
          >
            AFK
          </button>
        </div>
      </div>
    </header>
  );
}
