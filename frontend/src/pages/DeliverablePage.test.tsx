/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address, so the link to the run (still in the current app, 3000)
 * is told apart from this app's own.
 */
import { fireEvent, screen, within } from "@testing-library/react";
import type { Deliverable } from "@/lib/deliverable";
import { fakeApi, renderApp } from "@/test/renderApp";

const rows = Array.from({ length: 20 }, (_, i) => ({ invoice_no: `INV-${100 + i}`, amount: (i + 1) * 1000.5, vendor: i % 2 ? "Beta" : "Acme" }));
const SPEC: Deliverable = {
  title: "AP payment run check",
  subtitle: "14 invoices",
  summary: "Two look like duplicates.",
  currency: "INR",
  kpis: [
    { label: "Total value", value: 2620731.13, format: "currency", tone: "neutral" },
    { label: "Held", value: 3, format: "integer", tone: "bad", note: "Duplicates" },
  ],
  charts: [
    { title: "By vendor", kind: "bar", categories: ["Acme", "Beta"], series: [{ name: "Paid", values: [420000, 150000] }, { name: "Held", values: [0, 175007] }], format: "currency" },
    { title: "By status", kind: "donut", categories: ["Clean", "Held"], series: [{ name: "Count", values: [11, 3] }], format: "integer" },
  ],
  tables: [{ title: "Invoices", columns: [{ key: "invoice_no", label: "Invoice", format: "text" }, { key: "amount", label: "Amount", format: "currency" }, { key: "vendor", label: "Vendor", format: "text" }], rows, note: "Amounts include GST." }],
  findings: [{ tone: "bad", title: "Two likely duplicates", detail: "INV-102 matches INV-087." }],
  actions: [{ text: "Hold INV-102", owner: "AP team" }],
  sources: ["Ledger DB"],
  generatedAt: "2026-10-07T09:05:03.000Z",
};

function resultApi() {
  return {
    "GET /api/deliverables/d1": () => ({ body: { id: "d1", spec: SPEC, created_at: "2026-10-07T09:05:04.000Z", run_id: "r7", agent_id: "a1", agent_name: "Payment checker" } }),
    "GET /api/deliverables/gone": () => ({ status: 404, body: { error: "Not found" } }),
  };
}

test("a result: headline figures, charts, findings, and the downloads", async () => {
  fakeApi({ extra: resultApi() });
  renderApp("/deliverables/d1");
  expect(await screen.findByRole("heading", { name: "AP payment run check" })).toBeTruthy();
  expect(screen.getByText("₹26,20,731.13")).toBeTruthy(); // Indian grouping for INR
  expect(screen.getByText("Payment checker")).toBeTruthy();
  expect(screen.getByRole("link", { name: /Back to the run/ }).getAttribute("href")).toBe("http://localhost:3000/runs/r7");
  for (const [name, fmt] of [["Excel", "xlsx"], ["PDF", "pdf"], ["PowerPoint", "pptx"]]) {
    expect(screen.getByRole("link", { name }).getAttribute("href")).toBe(`/api/deliverables/d1/${fmt}`);
  }
  expect(screen.getByText("By vendor")).toBeTruthy();
  expect(screen.getByText("By status")).toBeTruthy();
  expect(screen.getByText("Two likely duplicates")).toBeTruthy();
  expect(screen.getByText("AP team")).toBeTruthy();
});

test("a table: the first rows, filtering, sorting and showing all", async () => {
  fakeApi({ extra: resultApi() });
  renderApp("/deliverables/d1");
  const card = (await screen.findByRole("heading", { name: /Invoices/ })).closest("section") as HTMLElement;
  const bodyRows = () => within(card).getAllByRole("row").slice(1);
  expect(bodyRows()).toHaveLength(15);
  fireEvent.click(within(card).getByRole("button", { name: "Show all 20 rows" }));
  expect(bodyRows()).toHaveLength(20);
  fireEvent.click(within(card).getByRole("columnheader", { name: /Amount/ }));
  fireEvent.click(within(card).getByRole("columnheader", { name: /Amount/ }));
  expect(within(bodyRows()[0]!).getByText("INV-119")).toBeTruthy(); // largest first
  fireEvent.change(within(card).getByPlaceholderText("Filter rows…"), { target: { value: "inv-105" } });
  expect(bodyRows()).toHaveLength(1);
  expect(within(card).getByText("Amounts include GST.")).toBeTruthy();
});

test("a result that is not there", async () => {
  fakeApi({ extra: resultApi() });
  renderApp("/deliverables/gone");
  expect(await screen.findByText("Result not found")).toBeTruthy();
});
