import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { emptySpec, type AgentSpec } from "@/lib/builder/types";
import { builtName, contractOf, declaredExt, handBack } from "@/lib/builder/output";
import { mainOf, type RunOutput } from "@/components/RunFiles";
import { DeliverablePicker } from "./DeliverablePicker";

// The deliverable as a contract: the same reading of free-text formats as
// backend/tests/test_output_contract.py, and the builder's picker.

const FILE_INPUT = {
  key: "f",
  label: "File",
  hint: "",
  type: "file" as const,
  required: true,
};
const WRITE = { id: "write_file", gate: "auto" as const };

describe("JSON data", () => {
  it("is chosen, never read from free text, and is a file the agent writes", () => {
    expect(contractOf({ output: { format: "JSON data" }, tools: [WRITE] }).type).toBe("answer");
    const c = contractOf({ output: { format: "JSON data", type: "json" }, tools: [WRITE] });
    expect(declaredExt(c)).toBe("json");
    expect(handBack(c, "Feed", "UTC").map((f) => f.name)).toEqual(["A JSON file (.json)", "Summary card"]);
  });

  it("offers to grant the action that writes it", () => {
    function Page() {
      const [spec, setSpec] = useState<AgentSpec>({ ...emptySpec(), tools: [] });
      return <DeliverablePicker spec={spec} set={(p) => setSpec({ ...spec, ...p })} writeFile={{ label: "Write a file", risk: "low" }} />;
    }
    render(<Page />);
    fireEvent.click(screen.getByRole("radio", { name: /JSON data/ }));
    expect(screen.getByText(/JSON data is written by the agent/)).toBeTruthy();
  });
});

describe("reading a free-text format as a type", () => {
  it.each([
    ["Markdown findings sheet", true, "md", []],
    ["Markdown report and checked CSV", true, "md", ["checked_copy"]],
    ["Dashboard with a bank reconciliation statement", true, "dashboard", []],
    ["Word document", false, "docx", []],
    ["Excel / CSV table", false, "csv", []],
    ["Executive deck", false, "pptx", []],
    ["Short answer", false, "answer", []],
  ])("%s", (format, file, type, also) => {
    const c = contractOf({
      output: { format },
      inputs: file ? [FILE_INPUT] : [],
      tools: [WRITE],
    });
    expect(c).toEqual({ type, also, required: true, inferred: true });
  });

  it("without write_file, a Markdown format is how the answer reads", () => {
    expect(contractOf({ output: { format: "markdown" }, inputs: [FILE_INPUT] }).type).toBe("answer");
    expect(contractOf({ output: { format: "Word report" } }).type).toBe("docx");
  });

  it("takes a typed contract as it is", () => {
    const c = contractOf({
      output: {
        format: "x",
        type: "pdf",
        also: ["xlsx_tables", "nonsense"],
        required: false,
      },
    });
    expect(c).toEqual({
      type: "pdf",
      also: ["xlsx_tables"],
      required: false,
      inferred: false,
    });
  });
});

describe("the main deliverable", () => {
  const file = (id: string, ext: string): RunOutput => ({
    id,
    name: `f.${ext}`,
    ext,
    sizeBytes: 1,
    url: `/api/documents/${id}`,
    createdAt: "",
  });

  it("is the file the contract declares, else the first document", () => {
    const files = [file("1", "docx"), file("2", "md")];
    expect(mainOf(files, declaredExt({ type: "md" }))).toBe("2");
    expect(mainOf(files, declaredExt({ type: "answer" }))).toBe("1");
    expect(declaredExt({ type: "dashboard" })).toBeNull();
  });

  it("is named as the platform names it", () => {
    expect(builtName("AP Duplicate Invoice Check", "docx", "Asia/Kolkata", new Date("2026-10-06T20:00:00Z"))).toBe("AP Duplicate Invoice Check - 07 Oct 2026.docx");
    expect(builtName("  ", "pdf", "America/New_York", new Date("2026-09-02T01:00:00Z"))).toBe("Result - 01 Sep 2026.pdf");
  });

  it("is listed first in what every run hands back", () => {
    const c = contractOf({
      output: { format: "", type: "docx", also: ["checked_copy"] },
    });
    expect(handBack(c, "B", "UTC", new Date("2026-10-07T09:00:00Z")).map((f) => [f.tag, f.main])).toEqual([
      ["DOCX", true],
      ["CSV", false],
      ["ANS", false],
    ]);
  });
});

function Harness({ start }: { start: Partial<AgentSpec> }) {
  const [spec, setSpec] = useState<AgentSpec>({
    ...emptySpec(),
    name: "AP Duplicate Invoice Check",
    ...start,
  });
  return (
    <>
      <DeliverablePicker spec={spec} set={(p) => setSpec((s) => ({ ...s, ...p }))} writeFile={{ label: "Write a file", risk: "low" }} />
      <pre data-testid="spec">{JSON.stringify({ output: spec.output, tools: spec.tools })}</pre>
    </>
  );
}
const saved = () => JSON.parse(screen.getByTestId("spec").textContent || "{}");

describe("the picker", () => {
  const agentB: Partial<AgentSpec> = {
    inputs: [FILE_INPUT],
    tools: [WRITE],
    output: { format: "Markdown report and checked CSV", instructions: "" },
  };

  it("shows how an older format was read, and confirms it as a typed contract", () => {
    render(<Harness start={agentB} />);
    expect(screen.getByRole("status").textContent).toContain(
      "Was “Markdown report and checked CSV” (free text). Read as: main deliverable Markdown report, also a checked copy of the uploaded file (CSV).",
    );
    expect(screen.getByRole("radio", { name: /Markdown report/ }).getAttribute("aria-checked")).toBe("true");
    const copy = screen.getByRole("checkbox", { name: /A checked copy of the uploaded file/ }) as HTMLInputElement;
    expect(copy.checked).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(saved().output).toEqual({
      format: "Markdown report",
      instructions: "",
      type: "md",
      also: ["checked_copy"],
      required: true,
    });
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("saves a chosen type, its extras and whether it is required", () => {
    render(<Harness start={agentB} />);
    fireEvent.click(screen.getByRole("radio", { name: /Word report/ }));
    fireEvent.click(
      screen.getByRole("checkbox", {
        name: /An Excel workbook of the result's tables/,
      }),
    );
    fireEvent.click(screen.getByRole("switch"));
    expect(saved().output).toMatchObject({
      type: "docx",
      format: "Word report",
      also: ["checked_copy", "xlsx_tables"],
      required: false,
    });
    expect(screen.getByText(/Not required\./)).toBeTruthy();
    expect(screen.getByText(/AP Duplicate Invoice Check - \d\d \w{3} \d{4}\.docx/)).toBeTruthy();
    // An Excel main deliverable has no separate Excel of the tables.
    fireEvent.click(screen.getByRole("radio", { name: /Excel workbook/ }));
    expect(saved().output.also).toEqual(["checked_copy"]);
    expect(screen.queryByRole("checkbox", { name: /An Excel workbook/ })).toBeNull();
  });

  it("offers a checked copy only to agents that take a file, and asks for write_file when the agent writes", () => {
    render(
      <Harness
        start={{
          inputs: [],
          tools: [],
          output: { format: "", instructions: "", type: "answer" },
        }}
      />,
    );
    expect(screen.queryByRole("checkbox", { name: /checked copy/ })).toBeNull();
    expect(screen.queryByText(/which is not granted/)).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: /CSV table/ }));
    expect(screen.getByText(/A csv table is written by the agent with the “Write a file” action, which is not granted\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Grant it" }));
    expect(saved().tools).toEqual([{ id: "write_file", gate: "auto" }]);
    expect(screen.queryByText(/which is not granted/)).toBeNull();
  });
});
