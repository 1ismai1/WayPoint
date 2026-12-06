import fs from "node:fs";
import path from "node:path";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";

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
    expect(screen.getByText("Auth Needed")).toBeInTheDocument();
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

  it("enforces locked 4-color palette invariants and pure white Company — Role heading on Deep Plum", async () => {
    const srcDir = path.resolve(__dirname, "..");
    const files = collectSourceFiles(srcDir);
    const forbiddenHexA = new RegExp(["#", "affc41"].join(""), "i");
    const forbiddenHexB = new RegExp(["#", "b2ff9e"].join(""), "i");

    for (const file of files) {
      const content = fs.readFileSync(file, "utf8");
      expect(content, `Forbidden palette hex found in ${file}`).not.toMatch(forbiddenHexA);
      expect(content, `Forbidden palette hex found in ${file}`).not.toMatch(forbiddenHexB);
    }

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/PORTFOLIO DEMO/i)).toBeInTheDocument();
    });

    const heading = screen.getByRole("heading", { name: /NVIDIA — Firmware Engineering Intern/i });
    expect(heading.className).toContain("text-white");
    const plumBanner = heading.closest("[data-plum-header='true']");
    expect(plumBanner).not.toBeNull();
    expect(plumBanner?.className).toContain("bg-[#3C1642]");
    expect(heading.innerHTML).not.toContain("#1DD3B0");
  });
});
