import { useState } from "react";
import type { TelemetrySnapshot } from "../types";

interface TelemetryDrawerProps {
  open: boolean;
  snapshot: TelemetrySnapshot | null;
  demoMode: boolean;
  onToggle: () => void;
  onStopAll: () => void;
  onRefreshProbe?: () => void;
}

export function formatEta(seconds: number | null | undefined): string {
  if (seconds == null || seconds <= 0) return "--";
  const mins = Math.floor(seconds / 60);
  const secs = Math.round(seconds % 60);
  return mins > 0 ? `~${mins}m ${secs}s left` : `~${secs}s left`;
}

export function TelemetryDrawer({
  open,
  snapshot,
  demoMode,
  onToggle,
  onStopAll,
  onRefreshProbe,
}: TelemetryDrawerProps) {
  const [filterCat, setFilterCat] = useState<string>("ALL");

  if (!open) return null;

  const phase = snapshot?.phase ?? "idle";
  const scout = snapshot?.scout;
  const grading = snapshot?.grading;
  const fill = snapshot?.fill;
  const ollama = snapshot?.ollama;
  const gemini = snapshot?.gemini;
  const events = (snapshot?.recent_events ?? [])
    .slice()
    .reverse()
    .filter((ev) => filterCat === "ALL" || ev.category.toLowerCase() === filterCat.toLowerCase());

  const gradePct =
    grading && grading.total > 0 ? Math.min(100, Math.round((grading.done / grading.total) * 100)) : 0;

  const loadedModelLabel =
    ollama?.loaded_models && ollama.loaded_models.length > 0
      ? ollama.loaded_models.map((m) => m.name || "model").join(", ")
      : ollama?.reachable === false
      ? "Ollama unreachable"
      : "No model loaded";

  return (
    <section
      aria-label="Behind-the-scenes live telemetry"
      className="border-t border-[var(--wp-border)] bg-[var(--wp-stone)] px-4 sm:px-6 py-3.5 space-y-3 anim-enter"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className="w-2 h-2 rounded-full live-dot"
            style={{
              backgroundColor: phase === "idle" ? "var(--wp-done)" : "var(--wp-brand)",
            }}
          />
          <span className="wp-mono text-xs font-semibold uppercase tracking-wider text-[var(--wp-ink)]">
            Behind-the-Scenes Live Console
          </span>
          <span className="wp-mono text-xs px-2 py-0.5 rounded-full border border-[var(--wp-border)] bg-[var(--wp-surface)] text-[var(--wp-smoke)]">
            {demoMode ? "DEMO TELEMETRY" : "SSE /api/events"}
          </span>
          <span className="wp-mono text-xs px-2 py-0.5 rounded-full bg-[var(--wp-brand-mist)] text-[var(--wp-brand)] font-semibold uppercase">
            {phase}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!demoMode && onRefreshProbe && (
            <button
              type="button"
              onClick={onRefreshProbe}
              className="tactile-btn px-2.5 py-1 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] text-xs wp-mono text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] cursor-pointer"
            >
              Probe Ollama
            </button>
          )}
          <button
            type="button"
            onClick={onToggle}
            className="tactile-btn px-2.5 py-1 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] text-xs wp-mono text-[var(--wp-smoke)] hover:text-[var(--wp-ink)] cursor-pointer"
          >
            Hide
          </button>
        </div>
      </div>

      {fill?.stalled && (
        <div
          role="alert"
          className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border-strong)] bg-[var(--wp-warn-mist)] p-3 flex flex-wrap items-center justify-between gap-3"
        >
          <div className="space-y-0.5">
            <div className="text-xs font-semibold text-[var(--wp-ink)]">
              Watchdog: Auto-fill stalled {Math.round(fill.stall_seconds)}s on{" "}
              <span className="wp-mono">{fill.current_selector || fill.stage || "current step"}</span>
            </div>
            <div className="text-xs text-[var(--wp-smoke)]">
              Check the Chrome window on CDP :9222 or stop safely to return the job to Ready for Review.
            </div>
          </div>
          <button
            type="button"
            onClick={onStopAll}
            className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white text-xs wp-mono font-semibold cursor-pointer"
          >
            Stop Safely
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2.5">
        <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] p-3 space-y-1">
          <div className="flex items-center justify-between text-xs">
            <span className="wp-mono uppercase text-[var(--wp-muted)]">Scout</span>
            <span className="wp-mono font-semibold text-[var(--wp-done)]">
              {scout?.running ? "SCANNING" : "IDLE"}
            </span>
          </div>
          <div className="text-xs font-semibold text-[var(--wp-ink)] tabular-nums">
            {scout?.total_found ?? 0} found · {scout?.inserted ?? 0} new
          </div>
          <div className="text-xs text-[var(--wp-smoke)] truncate">{scout?.message || "Ready"}</div>
        </div>

        <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] p-3 space-y-1.5">
          <div className="flex items-center justify-between text-xs">
            <span className="wp-mono uppercase text-[var(--wp-muted)]">Grader ETA</span>
            <span className="wp-mono font-semibold text-[var(--wp-brand)]">
              {grading?.running ? formatEta(grading.eta_seconds) : "IDLE"}
            </span>
          </div>
          <div className="flex items-center justify-between text-xs font-semibold text-[var(--wp-ink)] wp-mono">
            <span>
              {grading?.done ?? 0} / {grading?.total ?? 0} graded
            </span>
            {grading?.avg_s_per_job != null && (
              <span className="text-[var(--wp-muted)]">{grading.avg_s_per_job}s/job</span>
            )}
          </div>
          <div className="w-full h-1.5 rounded-full bg-[var(--wp-stone)] overflow-hidden">
            <div
              className="h-full bg-[var(--wp-brand)] transition-all duration-300"
              style={{ width: `${gradePct}%` }}
            />
          </div>
        </div>

        <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] p-3 space-y-1">
          <div className="flex items-center justify-between text-xs">
            <span className="wp-mono uppercase text-[var(--wp-muted)]">Ollama &amp; Gemini</span>
            <span
              className="wp-mono font-semibold"
              style={{ color: ollama?.cold_loading ? "var(--wp-warn)" : "var(--wp-done)" }}
            >
              {ollama?.cold_loading ? `LOADING ${Math.round(ollama.load_elapsed_s)}s` : "READY"}
            </span>
          </div>
          <div className="text-xs font-semibold wp-mono text-[var(--wp-ink)] truncate">
            {loadedModelLabel}
          </div>
          <div className="text-xs wp-mono text-[var(--wp-smoke)]">
            {gemini?.free?.configured
              ? `Gemini (${gemini.active_key === "free" ? "FREE key" : "PAID key"}): free ${gemini.free.requests} / ${gemini.free.limit} · paid ${gemini.daily_requests} / ${gemini.daily_limit} today`
              : `Gemini Tier 4: ${gemini?.daily_requests ?? 0} / ${gemini?.daily_limit ?? 500} today`}
          </div>
        </div>

        <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] p-3 space-y-1">
          <div className="flex items-center justify-between text-xs">
            <span className="wp-mono uppercase text-[var(--wp-muted)]">Auto-Fill Waterfall</span>
            <span className="wp-mono font-semibold text-[var(--wp-brand)]">
              {fill?.running ? `TIER ${fill.tier ?? 1}` : "IDLE"}
            </span>
          </div>
          <div className="text-xs font-semibold text-[var(--wp-ink)] truncate">
            {fill?.running
              ? `${fill.company || `Job #${fill.job_id}`} · ${fill.stage || "working"}`
              : "Waiting for next fill"}
          </div>
          <div className="text-xs wp-mono text-[var(--wp-smoke)]">
            {fill?.running
              ? `${fill.fields_filled ?? 0} fields filled`
              : grading?.last_verdict || "0 stalls"}
          </div>
        </div>
      </div>

      <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden">
        <div className="px-3 py-2 border-b border-[var(--wp-border)] bg-[var(--wp-canvas)] flex flex-wrap items-center justify-between gap-2">
          <span className="wp-mono text-xs font-semibold uppercase text-[var(--wp-smoke)]">
            Live Event Stream ({events.length})
          </span>
          <div className="flex flex-wrap gap-1">
            {["ALL", "scout", "grader", "fill", "warn"].map((cat) => {
              const active = filterCat === cat;
              return (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setFilterCat(cat)}
                  className={`px-2 py-0.5 rounded-full text-xs wp-mono cursor-pointer transition ${
                    active
                      ? "bg-[var(--wp-ink)] text-[var(--wp-canvas)] font-semibold"
                      : "text-[var(--wp-muted)] hover:text-[var(--wp-ink)]"
                  }`}
                >
                  {cat.toUpperCase()}
                </button>
              );
            })}
          </div>
        </div>
        <div className="max-h-40 overflow-y-auto p-2 space-y-1 wp-mono text-xs">
          {events.length === 0 ? (
            <div className="py-3 text-center text-[var(--wp-muted)]">
              No live events yet — run Scan, Grade, or Auto-Fill to stream behind-the-scenes steps.
            </div>
          ) : (
            events.slice(0, 25).map((ev) => (
              <div
                key={`${ev.id}-${ev.timestamp}`}
                className="flex items-start gap-2 px-2 py-1 rounded-[var(--wp-r-sm)] bg-[var(--wp-canvas)] border border-[var(--wp-border)]"
              >
                <span className="text-[var(--wp-muted)] shrink-0">
                  {ev.timestamp ? ev.timestamp.slice(11, 19) : "--:--:--"}
                </span>
                <span className="px-1.5 py-0.5 rounded-full bg-[var(--wp-brand-mist)] text-[var(--wp-brand)] font-semibold shrink-0 uppercase">
                  {ev.category}
                </span>
                <span className="text-[var(--wp-ink)] break-words">{ev.message}</span>
              </div>
            ))
          )}
        </div>
      </div>
    </section>
  );
}
