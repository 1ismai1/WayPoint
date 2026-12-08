import fs from "node:fs";
import path from "node:path";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import {
  INITIAL_DEMO_CREDENTIALS,
  INITIAL_DEMO_DAEMON_STATUS,
  INITIAL_DEMO_JOBS,
  INITIAL_DEMO_LEARNED_ANSWERS,
  INITIAL_DEMO_PROFILE,
} from "../data/demoData";

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function setupLiveFetchMock(
  overrides: (url: string, init?: RequestInit) => Response | Promise<Response> | null = () => null
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const custom = await overrides(url, init);
    if (custom) return custom;

    if (url === "/api/jobs" && (!init?.method || init.method === "GET")) {
      return makeJsonResponse(INITIAL_DEMO_JOBS);
    }
    if (url === "/api/profile" && (!init?.method || init.method === "GET")) {
      return makeJsonResponse(INITIAL_DEMO_PROFILE);
    }
    if (url === "/api/credentials" && (!init?.method || init.method === "GET")) {
      return makeJsonResponse(INITIAL_DEMO_CREDENTIALS);
    }
    if (url === "/api/learned-answers" && (!init?.method || init.method === "GET")) {
      return makeJsonResponse(INITIAL_DEMO_LEARNED_ANSWERS);
    }
    if (url === "/api/daemon/status") {
      return makeJsonResponse(INITIAL_DEMO_DAEMON_STATUS);
    }
    if (url === "/api/profile/resumes") {
      return makeJsonResponse({
        resumes: [
          "Firmware_SingleCol_v3.pdf",
          "SiliconVal_SingleCol_v2.pdf",
          "HardwarePCB_SingleCol_v2.pdf",
        ],
      });
    }
    if (url.startsWith("/api/telemetry/snapshot")) {
      return makeJsonResponse({
        phase: "grading",
        scout: {
          running: false,
          total_found: 15,
          inserted: 12,
          duplicates: 3,
          sources: { greenhouse: 6, ashby: 5, jobspy: 4 },
          message: "15 jobs found",
        },
        grading: {
          running: true,
          done: 10,
          total: 15,
          current_job_id: 101,
          current_company: "NVIDIA",
          current_title: "Firmware Engineering Intern",
          avg_s_per_job: 15.0,
          eta_seconds: 75,
          model: "qwen4:35b-a3b",
          last_verdict: "NVIDIA: 94/100 (READY_FOR_REVIEW)",
        },
        fill: {
          running: false,
          job_id: null,
          company: null,
          stage: null,
          tier: null,
          fields_filled: 0,
          fields_total: 0,
          current_selector: null,
          started_at: null,
          last_progress_at: null,
          stall_seconds: 0,
          stalled: false,
        },
        ollama: {
          reachable: true,
          loaded_models: [{ name: "qwen4:35b-a3b" }],
          cold_loading: false,
          load_elapsed_s: 0,
        },
        gemini: { daily_requests: 4, daily_limit: 500 },
        recent_events: [
          {
            id: 1,
            timestamp: "2026-12-08T05:00:00Z",
            category: "grader",
            stage: "grade_progress",
            message: "10/15 jobs graded · ~75s left",
            data: { done: 10, total: 15 },
          },
        ],
      });
    }
    return makeJsonResponse({ detail: `Unhandled ${url}` }, 404);
  });
}

function collectSourceFiles(dir: string): string[] {
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  const files: string[] = [];
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...collectSourceFiles(fullPath));
    } else if (/\.(ts|tsx|css|html)$/.test(entry.name)) {
      files.push(fullPath);
    }
  }
  return files;
}

describe("CareerOps Deep Plum Portfolio UI", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new Error("Backend unreachable in test"))
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("switches cleanly between [01] Review Queue, [02] Pipeline Kanban, and [03] Scout & Rules", async () => {
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/PORTFOLIO DEMO/i)).toBeInTheDocument();
    });

    // [01] Review Queue
    expect(screen.getByPlaceholderText(/Paste a Workday, iCIMS, Greenhouse/i)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /NVIDIA — Firmware Engineering Intern/i })).toBeInTheDocument();
    expect(screen.getByText(/LIVE CDP STAGE/i)).toBeInTheDocument();

    // Switch to [02] Pipeline Kanban
    fireEvent.click(screen.getByRole("button", { name: /\[02\].*Pipeline Kanban/i }));
    expect(screen.getByText(/APPLICATION PIPELINE/i)).toBeInTheDocument();
    expect(screen.getByText("Scouted")).toBeInTheDocument();
    expect(screen.getByText("Ready for Review")).toBeInTheDocument();
    expect(screen.getByText("Needs You")).toBeInTheDocument();
    expect(screen.getByText("Submitted")).toBeInTheDocument();
    expect(screen.getByText("Interview")).toBeInTheDocument();

    // Switch to [03] Scout & Rules
    fireEvent.click(screen.getByRole("button", { name: /\[03\].*Scout & Rules/i }));
    expect(screen.getByText(/SUPPORTED PORTALS/i)).toBeInTheDocument();
    expect(screen.getByText(/PURE OLLAMA & DEALBREAKERS/i)).toBeInTheDocument();
    expect(screen.getByText(/HARD GATEKEEPER RULES/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /SCAN NOW/i })).toBeInTheDocument();
  });

  it("stages a Workday URL, steps through Tier 1 -> CDP -> Guardrail, and marks submitted onto Kanban", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/PORTFOLIO DEMO/i)).toBeInTheDocument();
    });

    const urlInput = screen.getByPlaceholderText(/Paste a Workday, iCIMS, Greenhouse/i);
    fireEvent.change(urlInput, {
      target: { value: "https://intel.wd1.myworkdayjobs.com/External/job/Firmware-Coop-2027" },
    });
    fireEvent.click(screen.getByRole("button", { name: /ANALYZE & STAGE/i }));

    const stagedHeading = await screen.findByRole("heading", { name: /Intel — /i });
    expect(stagedHeading).toBeInTheDocument();

    // Trigger Tier 1 -> CDP -> Guardrail trace
    fireEvent.click(screen.getByRole("button", { name: /RUN AUTO-FILL/i }));
    expect(screen.getByText(/STEP 1 OF 4 · MY INFORMATION/i)).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(950);
    });
    expect(screen.getByText(/STEP 3 OF 4 · SCREENING QUESTIONS/i)).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(1100);
    });
    expect(screen.getByText(/HARD GUARDRAIL: SUBMIT BLOCKED/i)).toBeInTheDocument();

    // Mark submitted and verify Kanban Submitted column contains Intel
    fireEvent.click(screen.getByRole("button", { name: /MARK SUBMITTED/i }));
    fireEvent.click(screen.getByRole("button", { name: /\[02\].*Pipeline Kanban/i }));

    const submittedColumn = screen.getByTestId("kanban-col-SUBMITTED");
    expect(within(submittedColumn).getByText("Intel")).toBeInTheDocument();
  });

  it("opens ProfileMemoryModal to manage PII/compliance fields, write-only keyring credentials, and learned_answers", async () => {
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/PORTFOLIO DEMO/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Profile & Memory/i }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toBeInTheDocument();

    // PII & Compliance tab/fields
    const nameInput = within(dialog).getByLabelText(/Full Name/i) as HTMLInputElement;
    expect(nameInput.value).toBeTruthy();
    fireEvent.change(nameInput, { target: { value: "Alex Firmware" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /Save Profile/i }));
    expect(await within(dialog).findByText(/Profile saved/i)).toBeInTheDocument();

    // Keyring credential status (write-only, never displays stored passwords)
    fireEvent.click(within(dialog).getByRole("button", { name: /Keyring Credentials/i }));
    expect(within(dialog).getByText(/Write-Only OS Keyring/i)).toBeInTheDocument();
    const passwordInput = within(dialog).getByLabelText(/Password/i) as HTMLInputElement;
    expect(passwordInput.type).toBe("password");
    expect(passwordInput.value).toBe("");

    // Learned answers add & delete
    fireEvent.click(within(dialog).getByRole("button", { name: /Learned Answers/i }));
    const qInput = within(dialog).getByPlaceholderText(/Screening question text/i);
    const aInput = within(dialog).getByPlaceholderText(/Preferred answer/i);
    fireEvent.change(qInput, { target: { value: "Are you enrolled in an accredited co-op program?" } });
    fireEvent.change(aInput, { target: { value: "Yes, enrolled in B.Eng. Computer Engineering Co-op." } });
    fireEvent.click(within(dialog).getByRole("button", { name: /Add Answer/i }));

    expect(
      await within(dialog).findByText(/Are you enrolled in an accredited co-op program\?/i)
    ).toBeInTheDocument();

    const deleteButtons = within(dialog).getAllByRole("button", { name: /Delete/i });
    const countBefore = deleteButtons.length;
    fireEvent.click(deleteButtons[0]);
    await waitFor(() => {
      expect(within(dialog).queryAllByRole("button", { name: /Delete/i }).length).toBe(
        countBefore - 1
      );
    });
  });

  it("enforces Warm Parchment + Vivid Royal Plum palette invariants (zero neon green)", async () => {
    const srcDir = path.resolve(__dirname, "..");
    const files = collectSourceFiles(srcDir);
    const forbiddenHexA = new RegExp(["#", "affc41"].join(""), "i");
    const forbiddenHexB = new RegExp(["#", "b2ff9e"].join(""), "i");
    const forbiddenNeonGreen = new RegExp(["#", "1dd3b0"].join(""), "i");

    for (const file of files) {
      const content = fs.readFileSync(file, "utf8");
      expect(content, `Forbidden palette hex found in ${file}`).not.toMatch(forbiddenHexA);
      expect(content, `Forbidden palette hex found in ${file}`).not.toMatch(forbiddenHexB);
      expect(content, `Neon green hex found in ${file}`).not.toMatch(forbiddenNeonGreen);
    }

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/PORTFOLIO DEMO/i)).toBeInTheDocument();
    });

    const heading = screen.getByRole("heading", { name: /NVIDIA — Firmware Engineering Intern/i });
    expect(heading.className).toContain("text-white");
    const plumBanner = heading.closest("[data-plum-header='true']");
    expect(plumBanner).not.toBeNull();
    expect(plumBanner?.className).toContain("hero-wash");
  });

  it("opens the behind-the-scenes Telemetry Drawer from TopBar showing grading progress and ETA", async () => {
    const fetchMock = setupLiveFetchMock();
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/FASTAPI LIVE/i)).toBeInTheDocument();
    });

    const traceBtn = await screen.findByRole("button", { name: /Grading 10\/15/i });
    fireEvent.click(traceBtn);

    const drawer = screen.getByLabelText(/Behind-the-scenes live telemetry/i);
    expect(within(drawer).getByText(/10 \/ 15 graded/i)).toBeInTheDocument();
    expect(within(drawer).getByText(/~1m 15s left/i)).toBeInTheDocument();
    expect(within(drawer).getByText(/qwen4:35b-a3b/i)).toBeInTheDocument();
  });

  it("hides PREVIEW OTP PAUSE in Live mode and rolls back failed Live-mode mutations with surfaced errors", async () => {
    const fetchMock = setupLiveFetchMock((url, init) => {
      if (url === "/api/jobs/101" && init?.method === "PATCH") {
        return makeJsonResponse({ detail: "Resume PDF not found on disk" }, 400);
      }
      if (url === "/api/daemon/toggle" && init?.method === "POST") {
        return makeJsonResponse({ detail: "Daemon lock busy" }, 500);
      }
      if (url === "/api/profile" && init?.method === "PUT") {
        return makeJsonResponse({ detail: "Invalid profile email" }, 422);
      }
      if (url === "/api/jobs/109" && init?.method === "PATCH") {
        return makeJsonResponse({ detail: "Invalid status transition" }, 409);
      }
      return null;
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/FASTAPI LIVE/i)).toBeInTheDocument();
    });

    // Finding 3: PREVIEW OTP PAUSE must not render in Live mode
    expect(screen.queryByRole("button", { name: /PREVIEW OTP PAUSE/i })).not.toBeInTheDocument();

    // Finding 1a: Failed resume selection rolls back and surfaces error
    const resumeSelect = screen.getByLabelText(/PDF:/i) as HTMLSelectElement;
    expect(resumeSelect.value).toBe("Firmware_SingleCol_v3.pdf");
    fireEvent.change(resumeSelect, { target: { value: "SiliconVal_SingleCol_v2.pdf" } });
    await waitFor(() => {
      expect(screen.getByText(/Resume PDF not found on disk/i)).toBeInTheDocument();
    });
    expect(resumeSelect.value).toBe("Firmware_SingleCol_v3.pdf");

    // Finding 1b: Failed Autopilot toggle rolls back and surfaces error
    const autopilotBtn = screen.getByRole("button", { name: /AUTOPILOT: ON/i });
    fireEvent.click(autopilotBtn);
    await waitFor(() => {
      expect(screen.getByText(/Daemon lock busy/i)).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /AUTOPILOT: ON/i })).toBeInTheDocument();

    // Finding 1c: Failed profile save does not show success banner and displays alert
    fireEvent.click(screen.getByRole("button", { name: /Profile & Memory/i }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: /Save Profile/i }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/Invalid profile email/i);
    expect(within(dialog).queryByText(/Profile saved/i)).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: /CLOSE/i }));

    // Finding 1d: Failed Kanban status transition keeps card in Scouted and shows error alert
    fireEvent.click(screen.getByRole("button", { name: /\[02\].*Pipeline Kanban/i }));
    const scoutedCol = screen.getByTestId("kanban-col-SCOUTED");
    fireEvent.click(within(scoutedCol).getByRole("button", { name: /Promote -> Review/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Invalid status transition/i);
    expect(within(scoutedCol).getByText("Apple")).toBeInTheDocument();
  });

  it("debounces Q&A PATCH /api/jobs/{id} updates in Live mode instead of firing per keystroke", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const patchCalls: Array<{ url: string; body: string }> = [];
    const fetchMock = setupLiveFetchMock((url, init) => {
      if (url === "/api/jobs/101" && init?.method === "PATCH") {
        patchCalls.push({ url, body: String(init.body || "") });
        return makeJsonResponse(INITIAL_DEMO_JOBS[0]);
      }
      return null;
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/FASTAPI LIVE/i)).toBeInTheDocument();
    });

    const textarea = screen.getByLabelText(/low-level firmware debugging challenge/i) as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "Draft 1" } });
    fireEvent.change(textarea, { target: { value: "Draft 12" } });
    fireEvent.change(textarea, { target: { value: "Final debounced answer" } });

    expect(patchCalls.length).toBe(0);

    await act(async () => {
      vi.advanceTimersByTime(550);
    });

    expect(patchCalls.length).toBe(1);
    expect(patchCalls[0].body).toContain("Final debounced answer");
  });

  it("scopes Live SSE stage transitions to the currently selected job only", async () => {
    const fetchMock = setupLiveFetchMock();
    vi.stubGlobal("fetch", fetchMock);

    let activeSource: {
      onmessage: ((ev: MessageEvent) => void) | null;
      onerror: (() => void) | null;
      close: () => void;
    } | null = null;

    class MockEventSource {
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      close = vi.fn();
      constructor(_url: string) {
        activeSource = this;
      }
    }
    vi.stubGlobal("EventSource", MockEventSource);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/FASTAPI LIVE/i)).toBeInTheDocument();
    });

    expect(activeSource).not.toBeNull();
    // Live mode: an idle READY_FOR_REVIEW job shows its real state, not the step mock.
    expect(screen.getByText(/NOT STARTED/i)).toBeInTheDocument();

    // Background job 102 emits auth_paused & guardrail_triggered while job 101 is selected
    act(() => {
      activeSource?.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            job_id: 102,
            stage: "auth_paused",
            status: "NEEDS_HUMAN_AUTH",
            message: "OTP pause on AMD",
            timestamp: "2026-12-06T19:40:00Z",
            data: {},
          }),
        })
      );
    });

    // Selected job 101 must keep its own state (not hijacked by job 102)
    expect(screen.getByText(/NOT STARTED/i)).toBeInTheDocument();
    expect(screen.queryByText(/NEEDS_HUMAN_AUTH · EMAIL OTP GATE/i)).not.toBeInTheDocument();

    // Background job 102 status badge in queue list should still reflect NEEDS_HUMAN_AUTH (OTP)
    const amdRow = screen.getByRole("button", { name: /AMD.*Embedded Systems Co-op/i });
    expect(within(amdRow).getByText("OTP")).toBeInTheDocument();
  });
});
