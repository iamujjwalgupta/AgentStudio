import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { diffSpecs } from "@/lib/builder/specDiff";
import { emptySpec, runtimeOf, type AgentSpec } from "@/lib/builder/types";
import { RuntimePicker } from "./Builder";

// Choosing the runtime in the builder (workstream B): ADK only where the installation
// enables it, Classic always, and the switch named in what publishing would change.

function Picker({ start = emptySpec(), adkEnabled }: { start?: AgentSpec; adkEnabled: boolean }) {
  const [spec, setSpec] = useState<AgentSpec>(start);
  return (
    <>
      <RuntimePicker spec={spec} set={(p) => setSpec((s) => ({ ...s, ...p }))} adkEnabled={adkEnabled} />
      <output data-testid="runtime">{runtimeOf(spec)}</output>
    </>
  );
}

describe("the runtime an agent runs on", () => {
  it("is classic unless the spec names ADK", () => {
    expect(runtimeOf(emptySpec())).toBe("classic");
    expect(runtimeOf({ ...emptySpec(), runtime: "classic" })).toBe("classic");
    expect(runtimeOf({ ...emptySpec(), runtime: "adk" })).toBe("adk");
  });

  it("is not offered where ADK is not enabled", () => {
    const { container } = render(<Picker adkEnabled={false} />);
    expect(container.querySelector('[role="radiogroup"]')).toBeNull();
  });

  it("can be switched to ADK and back where ADK is enabled", () => {
    render(<Picker adkEnabled />);
    expect(screen.getByRole("radio", { name: "Classic" }).getAttribute("aria-checked")).toBe("true");
    fireEvent.click(screen.getByRole("radio", { name: "ADK" }));
    expect(screen.getByTestId("runtime").textContent).toBe("adk");
    expect(screen.getByText(/Approvals, limits, masking and the run record work exactly as on Classic/)).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "Classic" }));
    expect(screen.getByTestId("runtime").textContent).toBe("classic");
  });

  it("shows an agent already on ADK where ADK is off, so it can be switched back", () => {
    render(<Picker adkEnabled={false} start={{ ...emptySpec(), runtime: "adk" }} />);
    expect(screen.getByText(/ADK is not enabled here/)).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "Classic" }));
    expect(screen.getByTestId("runtime").textContent).toBe("classic");
    // Once back on Classic, ADK cannot be chosen again here.
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });

  it("is named in what publishing would change", () => {
    const before = emptySpec();
    const changes = diffSpecs(before, { ...before, runtime: "adk" }).changes;
    expect(changes).toContainEqual(
      expect.objectContaining({ section: "Identity", label: "Runtime", before: "Classic", after: "ADK" }),
    );
    expect(diffSpecs(before, { ...before, runtime: "classic" }).changes.some((c) => c.label === "Runtime")).toBe(false);
  });
});
