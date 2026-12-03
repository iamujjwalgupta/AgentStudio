import { fireEvent, screen } from "@testing-library/react";
import type { RunFormData } from "@/api/client";
import { fakeApi, renderApp } from "@/test/renderApp";

const FORM: RunFormData = {
  agentId: "a1",
  agentName: "Payment checker",
  spec: { purpose: "Check the payment run for duplicates." },
  published: true,
  inputs: [
    { key: "payment_run", label: "Payment run file", hint: "", type: "file", required: true, accept: ["csv", "excel"] },
    { key: "period", label: "Period", hint: "Which quarter", type: "choice", required: false, options: ["Q1", "Q2", "Q3"] },
    { key: "cut_off", label: "Cut-off date", hint: "", type: "date", required: false },
  ],
};

function formApi(form: RunFormData, runs: unknown[]) {
  return {
    "GET /api/agents/a1/run-form": () => ({ body: form }),
    "POST /api/documents": (init: RequestInit | undefined) => {
      const file = (init?.body as FormData).get("file") as File;
      return { body: { document: { id: "d1", name: file.name, size_bytes: file.size } } };
    },
    "POST /api/runs": (init: RequestInit | undefined) => {
      runs.push(JSON.parse(String(init?.body)));
      return { status: 202, body: { runId: "r9" } };
    },
    "GET /api/runs/r9": () => ({ status: 404, body: { error: "Not found" } }),
  };
}

test("the form asks for the agent's inputs, uploads the file first, then starts the run", async () => {
  const runs: unknown[] = [];
  fakeApi({ extra: formApi(FORM, runs) });
  const app = renderApp("/agents/a1/run");
  expect(await screen.findByRole("heading", { name: "Payment checker" })).toBeTruthy();
  expect(screen.getByText("Check the payment run for duplicates.")).toBeTruthy();
  expect(screen.getByText("Accepts .csv, .tsv, .xlsx")).toBeTruthy();
  const file = document.querySelector('input[type="file"]') as HTMLInputElement;
  // A file of the wrong kind is refused before anything is sent.
  fireEvent.change(file, { target: { files: [new File(["x"], "notes.pdf")] } });
  expect(screen.getByRole("alert").textContent).toBe(
    "Payment run file takes .csv, .tsv, .xlsx files; notes.pdf is not one of them.",
  );
  fireEvent.change(file, { target: { files: [new File(["a,b\n1,2\n"], "run.csv")] } });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "Q3" } });
  fireEvent.change(screen.getByPlaceholderText("Optional. Extra context for this run only."), {
    target: { value: "Hurry." },
  });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByText(/This run was not found/)).toBeTruthy();
  expect(app.location()).toBe("/runs/r9");
  expect(runs).toEqual([
    { agentId: "a1", values: { period: "Q3", payment_run: "run.csv" }, input: "Hurry.", dryRun: false, useDraft: false },
  ]);
});

test("a draft agent is rehearsed on its draft; a refusal is shown", async () => {
  const runs: unknown[] = [];
  const draft = { ...FORM, published: false, inputs: [] };
  fakeApi({
    extra: {
      ...formApi(draft, runs),
      "POST /api/runs": (init) => {
        runs.push(JSON.parse(String(init?.body)));
        return { status: 402, body: { error: "This agent has reached its monthly usage limit." } };
      },
    },
  });
  renderApp("/agents/a1/run");
  expect(await screen.findByText(/This agent is not published, so the draft will be used/)).toBeTruthy();
  expect(screen.getByText(/This agent asks for nothing in particular/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Rehearse" }));
  expect((await screen.findByRole("alert")).textContent).toBe("This agent has reached its monthly usage limit.");
  expect(runs).toEqual([{ agentId: "a1", values: {}, input: "", dryRun: true, useDraft: true }]);
});

test("an agent that is not there", async () => {
  fakeApi({ extra: { "GET /api/agents/zz/run-form": () => ({ status: 404, body: { error: "Not found" } }) } });
  renderApp("/agents/zz/run");
  expect(await screen.findByText("Agent not found")).toBeTruthy();
});
