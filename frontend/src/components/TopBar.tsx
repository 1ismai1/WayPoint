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
  const viewTitle =
    activeView === "queue"
      ? "[01] Review Queue"
      : activeView === "kanban"
      ? "[02] Pipeline Kanban"
      : "[03] Scout & Rules";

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
    <header className="bg-[var(--wp-surface)] border-b border-[var(--wp-border)] px-4 sm:px-6 py-3 flex flex-wrap items-center justify-between gap-3 text-[var(--wp-ink)]">
      <div className="flex flex-wrap items-center gap-2 text-xs wp-mono">
        <span className="text-[var(--wp-brand)] font-semibold">WayPoint</span>
        <span className="text-[var(--wp-muted)]">&gt;</span>
        <span className="text-[var(--wp-ink)] font-semibold">{viewTitle}</span>
        {demoMode ? (
          <span className="ml-1 px-2 py-0.5 rounded-[3px] bg-[var(--wp-brand-mist)] border border-[var(--wp-border-strong)] text-[var(--wp-brand)] text-xs wp-mono font-semibold">
            PORTFOLIO DEMO
          </span>
        ) : (
          <span
            className={`ml-1 px-2 py-0.5 rounded-[3px] border text-xs wp-mono font-semibold ${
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
          className={`tactile-btn ml-1 px-2.5 py-1 rounded-[4px] border text-xs wp-mono flex items-center gap-2 cursor-pointer ${
            pillBusy
              ? "bg-[var(--wp-brand-mist)] border-[var(--wp-brand)]/40 text-[var(--wp-brand)] font-semibold"
              : "bg-[var(--wp-canvas)] border-[var(--wp-border)] text-[var(--wp-smoke)] hover:border-[var(--wp-brand)]"
          }`}
        >
          <span
            className={`w-2 h-2 rounded-full ${pillBusy ? "live-dot" : ""}`}
            style={{ backgroundColor: pillBusy ? "var(--wp-brand)" : "var(--wp-done)" }}
          />
          <span>{pillLabel}</span>
          <span className="underline">{telemetryDrawerOpen ? "Hide" : "Trace"}</span>
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onToggleDarkTheme}
          title="Switch between Warm Parchment (Light) and Espresso Studio (Dark)"
          className="tactile-btn px-2.5 py-1.5 rounded-[4px] border border-[var(--wp-border)] bg-[var(--wp-canvas)] hover:border-[var(--wp-brand)] text-xs wp-mono text-[var(--wp-smoke)] cursor-pointer"
        >
          {darkTheme ? "Parchment" : "Espresso"}
        </button>

        <button
          type="button"
          onClick={onStop}
          title="Stop whatever is running: auto-fill, scan or grading"
          className="tactile-btn px-3 py-1.5 rounded-[4px] border border-[var(--wp-danger)] bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] text-xs wp-mono font-semibold cursor-pointer hover:bg-[var(--wp-danger)] hover:text-white"
        >
          {stopMsg ?? "■ STOP"}
        </button>

        <button
          type="button"
          onClick={onToggleAutopilot}
          className={`tactile-btn px-3 py-1.5 rounded-[4px] border text-xs wp-mono flex items-center gap-2 cursor-pointer ${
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

        <div className="inline-flex rounded-[4px] border border-[var(--wp-border)] bg-[var(--wp-stone)] p-0.5">
          <button
            type="button"
            onClick={() => onSetLiveMode(true)}
            className={`px-2.5 py-1 rounded-[3px] text-xs wp-mono cursor-pointer transition ${
              liveMode
                ? "bg-[var(--wp-surface)] text-[var(--wp-ink)] font-semibold shadow-sm"
                : "text-[var(--wp-muted)]"
            }`}
          >
            LIVE
          </button>
          <button
            type="button"
            onClick={() => onSetLiveMode(false)}
            className={`px-2.5 py-1 rounded-[3px] text-xs wp-mono cursor-pointer transition ${
              !liveMode
                ? "bg-[var(--wp-surface)] text-[var(--wp-ink)] font-semibold shadow-sm"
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
