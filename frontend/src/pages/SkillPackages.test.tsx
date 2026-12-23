import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Me } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const at = "2026-12-01T10:00:00.000Z";
const SKILL = {
  id: "s1", name: "invoice-matching", label: "Matching rules", description: "Use when matching invoices.", instructions: "Read references/rules.md.",
  author: "Ann Lee", used_by: 2, created_at: at, updated_at: at, status: "active", retired_at: null, myRequest: null, version: 3, files: 2,
};
const VERSIONS = [
  { version: 3, label: "Matching rules", note: "Added references/rules.md", author: "Ann Lee", created_at: at, files: 2, length: 25 },
  { version: 2, label: "Matching rules", note: "Changed outside the version history", author: null, created_at: at, files: 1, length: 20 },
  { version: 1, label: "Matching rules", note: "", author: "Ann Lee", created_at: at, files: 0, length: 10 },
];
const FOUND = {
  name: "invoice-matching", label: "Matching rules", description: "Use when matching invoices.", instructions: "New rules.",
  files: [{ path: "references/rules.md", size: 2048 }], notes: ["Left out, not in references/, assets/, scripts/: README.md."],
  concerns: ["Its scripts (1) are kept with it and are never run here."], existing: null, canReplace: true,
};
const BOB: Me = { ...ANN, id: "u-3", name: "Bob Ray", is_owner: false, role: "builder", permissions: [], can_manage_members: false, can_publish: false };

function packagesApi(opts: { canEdit?: boolean; found?: object; refuse?: string; skill?: object } = {}) {
  const canEdit = opts.canEdit ?? true;
  const sent: { what: string; form: Record<string, unknown> }[] = [];
  const formOf = (init?: RequestInit) => Object.fromEntries(init?.body instanceof FormData ? [...init.body.entries()].map(([k, v]) => [k, v instanceof File ? v.name : v]) : []);
  const log = (what: string, init?: RequestInit) => sent.push({ what, form: formOf(init) });
  const skill = { ...SKILL, ...opts.skill };
  const extra: NonNullable<NonNullable<Parameters<typeof fakeApi>[0]>["extra"]> = {
    "GET /api/skills": () => ({ body: { skills: [skill], canEdit, canRestore: canEdit, downloadWindowDays: 7 } }),
    "GET /api/skills/s1": () => ({
      body: { skill, agents: [], versions: VERSIONS, files: [{ path: "references/rules.md", size: 2048 }, { path: "scripts/run.py", size: 90 }], extra: {} },
    }),
    "GET /api/skills/s1/file": (_i, url) => ({ body: { path: url.searchParams.get("path"), size: 9, text: "Tolerance is 2%." } }),
    "GET /api/skills/s1/versions/1": () => ({ body: { version: { version: 1, description: "Old summary.", instructions: "As it was at first.", files: [] } } }),
    "GET /api/audit": () => ({ body: { events: [] } }),
    "POST /api/skills/import": (init) => {
      log("import", init);
      if (opts.refuse) return { status: 400, body: { error: opts.refuse } };
      return formOf(init).check ? { body: opts.found ?? FOUND } : { body: { skill: { label: "Matching rules", version: 4 }, replaced: true } };
    },
    "POST /api/skills/s1/files": (init) => (log("add", init), { body: { version: 4 } }),
    "DELETE /api/skills/s1/files": (_i, url) => (log(`remove ${url.searchParams.get("path")}`), { body: { version: 4 } }),
    "POST /api/skills/s1/versions/1/restore": () => (log("restore 1"), { body: { skill: { label: "Matching rules", version: 4 } } }),
  };
  return { sent, extra };
}

async function choose(name = "skill.zip") {
  fireEvent.click(await screen.findByRole("button", { name: /Import/ }));
  const dialog = screen.getByRole("dialog", { name: "Import a skill" });
  fireEvent.change(within(dialog).getByLabelText("Skill package"), { target: { files: [new File(["x"], name)] } });
  return dialog;
}

test("a package is looked at before it is imported", async () => {
  const api = packagesApi();
  fakeApi({ extra: api.extra });
  renderApp("/skills");
  const dialog = await choose();
  expect(await within(dialog).findByText("references/rules.md")).toBeTruthy();
  expect(dialog.textContent).toContain("2 KB");
  expect(dialog.textContent).toContain("are never run here");
  expect(dialog.textContent).toContain("Left out");
  expect(api.sent).toEqual([{ what: "import", form: { file: "skill.zip", check: "1" } }]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Import skill" }));
  expect(await screen.findByText(/Imported "Matching rules". Attach it to an agent/)).toBeTruthy();
  expect(api.sent.at(-1)).toEqual({ what: "import", form: { file: "skill.zip" } });
});

test("over a skill that is there, it says what changes, and only admins may", async () => {
  const existing = { id: "s1", label: "Matching rules", status: "active", version: 3, used_by: 2 };
  const api = packagesApi({ found: { ...FOUND, existing } });
  fakeApi({ extra: api.extra });
  renderApp("/skills");
  const dialog = await choose();
  expect((await within(dialog).findByText(/becomes its version 4/)).textContent).toContain("2 agents use it from the next run. Version 3 is kept.");
  fireEvent.click(within(dialog).getByRole("button", { name: "Import as version 4" }));
  expect(await screen.findByText('Imported "Matching rules" as version 4.')).toBeTruthy();
  expect(api.sent.at(-1)!.form).toEqual({ file: "skill.zip", replace: "1" });
  cleanup();

  fakeApi({ me: BOB, extra: packagesApi({ canEdit: false, found: { ...FOUND, existing, canReplace: false } }).extra });
  renderApp("/skills");
  const theirs = await choose();
  expect(await within(theirs).findByText(/Only the workspace owner and admins can replace/)).toBeTruthy();
  expect((within(theirs).getByRole("button", { name: "Import skill" }) as HTMLButtonElement).disabled).toBe(true);
});

test("a package that cannot be used says why, and another can be chosen", async () => {
  fakeApi({ extra: packagesApi({ refuse: "There is no SKILL.md in the .zip." }).extra });
  renderApp("/skills");
  const dialog = await choose();
  expect((await within(dialog).findByRole("alert")).textContent).toBe("There is no SKILL.md in the .zip.");
  expect((within(dialog).getByRole("button", { name: "Import skill" }) as HTMLButtonElement).disabled).toBe(true);
  expect(within(dialog).getByText("Choose another")).toBeTruthy();
});

async function panel(tab: RegExp) {
  fireEvent.click(await screen.findByText("Matching rules", { selector: ".sk-name b" }));
  const p = screen.getByRole("dialog", { name: "Matching rules" });
  fireEvent.click(within(p).getByRole("tab", { name: tab }));
  return p;
}

test("a skill's files: read, added and removed", async () => {
  const api = packagesApi();
  fakeApi({ extra: api.extra });
  renderApp("/skills");
  const p = await panel(/Files/);
  expect(p.textContent).toContain("version 3");
  fireEvent.click(await within(p).findByRole("button", { name: "references/rules.md" }));
  expect(await within(p).findByText("Tolerance is 2%.")).toBeTruthy();
  expect(within(p).getByRole("link", { name: /Download as a package/ }).getAttribute("href")).toBe("/api/skills/s1/package");
  fireEvent.change(within(p).getByLabelText("Folder"), { target: { value: "assets" } });
  fireEvent.change(within(p).getByLabelText("Files to add"), { target: { files: [new File(["x"], "rates.csv")] } });
  await waitFor(() => expect(api.sent.at(-1)).toEqual({ what: "add", form: { folder: "assets", files: "rates.csv" } }));
  fireEvent.click(await within(p).findByRole("button", { name: "Remove scripts/run.py" }));
  fireEvent.click(within(p).getByRole("button", { name: "Remove" })); // asked first
  await waitFor(() => expect(api.sent.at(-1)!.what).toBe("remove scripts/run.py"));
});

test("versions: what each was, and bringing one back", async () => {
  const api = packagesApi();
  fakeApi({ extra: api.extra });
  renderApp("/skills");
  const p = await panel(/Versions/);
  expect(await within(p).findByText("Changed outside the version history")).toBeTruthy();
  expect(within(p).queryByRole("button", { name: "Bring back version 3" })).toBeNull(); // it is the latest
  fireEvent.click(within(p).getByRole("button", { name: "View version 1" }));
  expect(await within(p).findByText("As it was at first.")).toBeTruthy();
  fireEvent.click(within(p).getByRole("button", { name: "Bring back version 1" }));
  expect(p.textContent).toContain("2 agents use it from the next run. Nothing is lost.");
  fireEvent.click(within(p).getByRole("button", { name: "Bring it back" }));
  expect(await screen.findByText('Version 1 of "Matching rules" is back, as version 4.')).toBeTruthy();
});

test("others read the files and versions, and change nothing", async () => {
  fakeApi({ me: BOB, extra: packagesApi({ canEdit: false }).extra });
  renderApp("/skills");
  const p = await panel(/Files/);
  expect(await within(p).findByText("references/rules.md")).toBeTruthy();
  expect(within(p).queryByRole("button", { name: /Remove|Add files/ })).toBeNull();
  expect(within(p).queryByRole("link", { name: /Download as a package/ })).toBeNull();
  fireEvent.click(within(p).getByRole("tab", { name: /Versions/ }));
  expect(await within(p).findByRole("button", { name: "View version 1" })).toBeTruthy();
  expect(within(p).queryByRole("button", { name: /Bring back/ })).toBeNull();
});

test("editing an imported skill keeps the name it came with until its title changes", async () => {
  fakeApi({ extra: packagesApi().extra });
  renderApp("/skills");
  fireEvent.click(await screen.findByRole("button", { name: "Edit Matching rules" }));
  const editor = screen.getByRole("dialog", { name: "Matching rules" });
  expect(editor.textContent).toContain("Agents load it as invoice-matching");
  expect(editor.textContent).not.toContain("renamed from");
  fireEvent.change(within(editor).getByPlaceholderText("Invoice reconciliation"), { target: { value: "New title" } });
  expect(editor.textContent).toContain("Agents load it as new-title · renamed from invoice-matching");
});
