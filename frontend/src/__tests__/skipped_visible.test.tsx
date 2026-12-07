import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { KanbanView } from "../components/KanbanView";
import { INITIAL_DEMO_JOBS } from "../data/demoData";
import type { Job } from "../types";

describe("skipped jobs stay visible", () => {
  it("shows a SKIPPED job in the Kanban 'Needs You' column", () => {
    const job: Job = { ...INITIAL_DEMO_JOBS[0], id: 999, company: "Current Lighting", status: "SKIPPED" };
    render(<KanbanView jobs={[job]} onInspectJob={() => {}} onTransitionStatus={() => {}} />);
    const col = screen.getByTestId("kanban-col-NEEDS_HUMAN_AUTH");
    expect(within(col).getByText("Current Lighting")).toBeInTheDocument();
  });
});
