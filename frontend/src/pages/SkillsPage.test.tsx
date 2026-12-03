/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address, so a link that should open the current app (3000)
 * cannot pass by accident.
 */
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";
import type { Me } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const iso = (daysAgo: number) => new Date(Date.now() - daysAgo * 864e5).toISOString();
type S = Record<string, any>;
const skill = (over: S): S => ({
  id: "s1", name: "bank-reconciliation", label: "Bank reconciliation", description: "Use when matching a ledger to a statement.",
  instructions: "## Matching\n1. Reference first.\n2. Then date and amount.", author: "Ann Lee", used_by: 2,
  created_at: iso(30), updated_at: iso(2), status: "active", retired_at: null, myRequest: null, ...over,
});
const SKILLS: S[] = [
  skill({}),
  skill({ id: "s2", name: "ticket-triage", label: "Ticket triage", description: "", used_by: 0, updated_at: iso(1), author: "Bob Ray" }),
  skill({ id: "s3", name: "old-way", label: "Old way", status: "retired", used_by: 1, retired_at: iso(5) }),
];

function skillsApi(opts: { skills?: S[]; canEdit?: boolean; draftFails?: string; deleteFails?: boolean } = {}) {
  let skills = [...(opts.skills ?? SKILLS)];
  const canEdit = opts.canEdit ?? true;
  const sent: { method: string; path: string; body: any }[] = [];
  const log = (method: string, url: URL, init?: RequestInit) =>
    sent.push({ method, path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
  const handlers: Record<string, (init: RequestInit | undefined, url: URL) => { status?: number; body: unknown }> = {
    "GET /api/skills": () => ({ body: { skills, canEdit, canRestore: canEdit, downloadWindowDays: 7 } }),
    "POST /api/skills": (init, url) => {
      log("POST", url, init);
      const b = JSON.parse(String(init?.body));
      skills = [...skills, skill({ id: "s9", name: "new-one", label: b.label, description: b.description, instructions: b.instructions, used_by: 0 })];
      return { body: { skill: { label: b.label } } };
    },
    "POST /api/skills/draft": (init, url) => {
      log("POST", url, init);
      return opts.draftFails
        ? { status: 400, body: { detail: opts.draftFails } }
        : { body: { draft: { label: "Duplicate Invoice Check", name: "duplicate-invoice-check", description: "Use when paying invoices.", instructions: "1. Look for the same number." } } };
    },
    "GET /api/audit": () => ({ body: { events: [{ id: "1", action: "Edited skill", actor_name: "Ann Lee", at: iso(2), detail: { renamedFrom: "bank-rec" } }] } }),
  };
  for (const s of SKILLS.concat(skill({ id: "s9" }))) {
    handlers[`GET /api/skills/${s.id}`] = () => ({
      body: { skill: s, agents: [{ id: "a1", name: "Invoice matcher", status: "published", published_ver: 4, in_draft: true, in_live: true }] },
    });
    handlers[`PATCH /api/skills/${s.id}`] = (init, url) => {
      log("PATCH", url, init);
      return { body: { skill: { label: JSON.parse(String(init?.body)).label } } };
    };
    handlers[`DELETE /api/skills/${s.id}`] = (init, url) => {
      log("DELETE", url, init);
      if (opts.deleteFails) return { status: 403, body: { detail: "That password is not correct." } };
      skills = skills.filter((x) => x.id !== s.id);
      return { body: { ok: true, label: s.label, agentsAffected: s.used_by } };
    };
    handlers[`POST /api/skills/${s.id}/retire`] = (init, url) => {
      log("POST", url, init);
      const action = JSON.parse(String(init?.body)).action;
      skills = skills.map((x) => (x.id === s.id ? { ...x, status: action === "retire" ? "retired" : "active" } : x));
      return { body: { skill: {}, agentsAffected: s.used_by } };
    };
    handlers[`POST /api/skills/${s.id}/download-request`] = (init, url) => {
      log("POST", url, init);
      skills = skills.map((x) => (x.id === s.id ? { ...x, myRequest: { id: "r1", status: "pending", expires_at: null, decision_note: null, decided_by_name: null } } : x));
      return { body: { request: { id: "r1", status: "pending" } } };
    };
  }
  return { sent, handlers };
}

const BOB: Me = { ...ANN, id: "u-3", name: "Bob Ray", is_owner: false, role: "builder", permissions: [], can_manage_members: false, can_publish: false };
const rowOf = (label: string) => screen.getByText(label, { selector: ".sk-name b" }).closest(".sk-row") as HTMLElement;

test("the skills, with how many agents hold each, and the numbers that filter them", async () => {
  fakeApi({ extra: skillsApi().handlers });
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  expect(rowOf("Bank reconciliation").textContent).toContain("bank-reconciliation");
  expect(rowOf("Bank reconciliation").textContent).toContain("2 agents");
  expect(rowOf("Ticket triage").textContent).toContain("No summary — an agent has nothing to judge on.");
  expect(rowOf("Ticket triage").textContent).toContain("Unattached");
  expect(screen.queryByText("Old way")).toBeNull(); // retired ones are under Retired

  fireEvent.click(screen.getByRole("button", { name: /Not attached yet/ }));
  expect(screen.queryByText("Bank reconciliation")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Retired/ }));
  expect(rowOf("Old way").textContent).toContain("Retired · 1 held");
  fireEvent.click(screen.getByRole("button", { name: /Active skills/ }));
  fireEvent.change(screen.getByLabelText("Search skills"), { target: { value: "bob" } });
  expect(screen.getByText("Ticket triage")).toBeTruthy();
  expect(screen.queryByText("Bank reconciliation")).toBeNull();
  fireEvent.change(screen.getByLabelText("Search skills"), { target: { value: "" } });
  fireEvent.change(screen.getByLabelText("Sort"), { target: { value: "updated" } });
  expect([...document.querySelectorAll(".sk-name b")].map((b) => b.textContent)).toEqual(["Ticket triage", "Bank reconciliation"]);
});

test("a skill's panel: what agents see, who holds it (opening in the current app), and its history", async () => {
  fakeApi({ extra: skillsApi().handlers });
  renderApp("/skills");
  fireEvent.click(await screen.findByText("Bank reconciliation"));
  const panel = screen.getByRole("dialog", { name: "Bank reconciliation" });
  expect(panel.textContent).toContain("Use when matching a ledger to a statement.");
  expect(within(panel).getByRole("heading", { name: "Matching" })).toBeTruthy(); // rendered markdown
  fireEvent.click(within(panel).getByRole("tab", { name: /Agents/ }));
  const agent = await within(panel).findByRole("link", { name: /Invoice matcher/ });
  expect(agent.getAttribute("href")).toBe("http://localhost:3000/agents/a1");
  expect(agent.textContent).toContain("Live in v4 · and in the draft");
  fireEvent.click(within(panel).getByRole("tab", { name: "History" }));
  expect(await within(panel).findByText("Renamed from bank-rec")).toBeTruthy();
});

test("writing a skill: drafted from a sentence, read, then created", async () => {
  const api = skillsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  fireEvent.click(screen.getByRole("button", { name: /Write a skill/ }));
  const editor = screen.getByRole("dialog", { name: "Untitled skill" });
  fireEvent.click(within(editor).getByRole("button", { name: "Bank reconciliation" })); // an example brief
  fireEvent.click(within(editor).getByRole("button", { name: /Draft it/ }));
  await waitFor(() => expect((within(editor).getByPlaceholderText("Invoice reconciliation") as HTMLInputElement).value).toBe("Duplicate Invoice Check"));
  expect(api.sent[0]!.body.brief).toContain("match on reference first");
  expect(editor.textContent).toContain("Agents load it as duplicate-invoice-check");
  expect(editor.textContent).toContain("Drafted from your description — read it through before saving");
  fireEvent.click(within(editor).getByRole("button", { name: "Create skill" }));
  expect(await screen.findByText(/Created "Duplicate Invoice Check"/)).toBeTruthy();
  expect(api.sent.at(-1)).toEqual({
    method: "POST",
    path: "/api/skills",
    body: { label: "Duplicate Invoice Check", description: "Use when paying invoices.", instructions: "1. Look for the same number." },
  });
});

test("when drafting cannot run, the editor says why", async () => {
  fakeApi({ extra: skillsApi({ draftFails: "No workspace AI key is chosen, so drafting is off." }).handlers });
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  fireEvent.click(screen.getByRole("button", { name: /Write a skill/ }));
  const editor = screen.getByRole("dialog");
  fireEvent.change(within(editor).getByPlaceholderText(/How does your team do this/), { target: { value: "Our close checklist" } });
  fireEvent.click(within(editor).getByRole("button", { name: /Draft it/ }));
  expect(await within(editor).findByText("No workspace AI key is chosen, so drafting is off.")).toBeTruthy();
});

test("editing warns that agents holding it change, and saves", async () => {
  const api = skillsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  fireEvent.click(within(rowOf("Bank reconciliation")).getByRole("button", { name: "Edit Bank reconciliation" }));
  const editor = screen.getByRole("dialog", { name: "Bank reconciliation" });
  expect(editor.textContent).toContain("2 agents hold this skill. Saving changes how they work from the next run");
  const save = within(editor).getByRole("button", { name: "Save changes" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true); // nothing changed yet
  fireEvent.change(within(editor).getByPlaceholderText("Invoice reconciliation"), { target: { value: "Bank rec" } });
  expect(editor.textContent).toContain("renamed from bank-reconciliation");
  fireEvent.click(save);
  expect(await screen.findByText(/Saved "Bank rec"/)).toBeTruthy();
  expect(api.sent.at(-1)).toMatchObject({ method: "PATCH", path: "/api/skills/s1", body: { label: "Bank rec" } });
});

test("retiring, restoring and deleting (with the password)", async () => {
  const api = skillsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  fireEvent.click(within(rowOf("Bank reconciliation")).getByRole("button", { name: "Retire Bank reconciliation" }));
  const retire = screen.getByRole("dialog", { name: "Retire “Bank reconciliation”?" });
  expect(retire.textContent).toContain("2 agents hold it");
  fireEvent.click(within(retire).getByRole("button", { name: /Retire skill/ }));
  expect(await screen.findByText(/Retired "Bank reconciliation". 2 agents stop using it from the next run./)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: /Retired/ }));
  fireEvent.click(within(rowOf("Old way")).getByRole("button", { name: "Restore Old way" }));
  expect(await screen.findByText(/Restored "Old way". 1 agent uses it again from the next run./)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: /Active skills/ }));
  fireEvent.click(within(await waitFor(() => rowOf("Ticket triage"))).getByRole("button", { name: "Delete Ticket triage" }));
  const del = screen.getByRole("dialog", { name: "Delete “Ticket triage”?" });
  expect((within(del).getByRole("button", { name: "Delete skill" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(within(del).getByPlaceholderText("Re-enter your password to confirm"), { target: { value: "pw" } });
  fireEvent.click(within(del).getByRole("button", { name: "Delete skill" }));
  expect(await screen.findByText(/Deleted "Ticket triage"/)).toBeTruthy();
  expect(api.sent.map((x) => `${x.method} ${x.path}`)).toEqual([
    "POST /api/skills/s1/retire", "POST /api/skills/s3/retire", "DELETE /api/skills/s2",
  ]);
  expect(api.sent[2]!.body).toEqual({ password: "pw" });
});

test("a wrong password stays in the dialog", async () => {
  fakeApi({ extra: skillsApi({ deleteFails: true }).handlers });
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  fireEvent.click(within(rowOf("Bank reconciliation")).getByRole("button", { name: "Delete Bank reconciliation" }));
  const del = screen.getByRole("dialog");
  fireEvent.change(within(del).getByPlaceholderText("Re-enter your password to confirm"), { target: { value: "nope" } });
  fireEvent.click(within(del).getByRole("button", { name: "Delete skill" }));
  expect(await within(del).findByText("That password is not correct.")).toBeTruthy();
});

test("admins download a skill as a file directly", async () => {
  fakeApi({ extra: skillsApi().handlers });
  const blobs: Blob[] = [];
  // Only the two functions a download uses; URL itself stays (the fake API builds URLs).
  vi.stubGlobal("URL", Object.assign(class extends URL {}, {
    createObjectURL: (b: Blob) => (blobs.push(b), "blob:x"),
    revokeObjectURL: () => {},
  }));
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  fireEvent.click(within(rowOf("Bank reconciliation")).getByRole("button", { name: "Download as Markdown" }));
  expect(click).toHaveBeenCalled();
  // jsdom's Blob has no .text(); read it the way a browser without it would.
  const text = await new Promise<string>((done) => {
    const r = new FileReader();
    r.onload = () => done(String(r.result));
    r.readAsText(blobs[0]!);
  });
  expect(text).toBe(
    '---\nname: bank-reconciliation\nlabel: "Bank reconciliation"\ndescription: "Use when matching a ledger to a statement."\n---\n\n' +
      "# Bank reconciliation\n\n## Matching\n1. Reference first.\n2. Then date and amount.",
  );
  vi.unstubAllGlobals();
});

test("others read only, and ask an admin before taking a skill out", async () => {
  const api = skillsApi({ canEdit: false });
  fakeApi({ me: BOB, extra: api.handlers });
  renderApp("/skills");
  await screen.findByText("Bank reconciliation");
  const row = rowOf("Bank reconciliation");
  expect(within(row).queryByRole("button", { name: /Edit/ })).toBeNull();
  fireEvent.click(within(row).getByRole("button", { name: /Request download — an admin must approve/ }));
  const ask = screen.getByRole("dialog", { name: "Download “Bank reconciliation”?" });
  expect(ask.textContent).toContain("it works once, within 7 days");
  fireEvent.change(within(ask).getByPlaceholderText(/Sharing the reconciliation steps/), { target: { value: "Audit pack" } });
  fireEvent.click(within(ask).getByRole("button", { name: "Send request" }));
  expect(await screen.findByText(/Download of "Bank reconciliation" requested/)).toBeTruthy();
  expect(api.sent.at(-1)).toEqual({ method: "POST", path: "/api/skills/s1/download-request", body: { reason: "Audit pack" } });
  await waitFor(() =>
    expect(within(rowOf("Bank reconciliation")).getByRole("button", { name: "Download requested — waiting for an admin" })).toBeTruthy(),
  );
  fireEvent.click(screen.getByText("Bank reconciliation"));
  expect(screen.getByRole("dialog").textContent).toContain("Read-only. Only the workspace owner and admins can edit or copy a skill");
});

test("anyone may write a skill, but only admins get the file from the editor", async () => {
  for (const [me, canEdit, offered] of [[BOB, false, false], [undefined, true, true]] as const) {
    fakeApi({ ...(me ? { me } : {}), extra: skillsApi({ canEdit }).handlers });
    renderApp("/skills");
    fireEvent.click(await screen.findByRole("button", { name: /Write a skill/ }));
    fireEvent.change(screen.getByPlaceholderText(/Normalise both files/), { target: { value: "1. Look." } });
    expect(!!screen.queryByRole("button", { name: /Download \.md/ })).toBe(offered);
    cleanup();
  }
});

test("an approved download is used once, from this app's API", async () => {
  const approved = { id: "r7", status: "approved", expires_at: iso(-5), decision_note: null, decided_by_name: "Ann Lee" };
  fakeApi({ me: BOB, extra: skillsApi({ canEdit: false, skills: [skill({ myRequest: approved })] }).handlers });
  const assigned: string[] = [];
  vi.stubGlobal("location", { ...window.location, set href(v: string) { assigned.push(v); } });
  renderApp("/skills");
  const button = await screen.findByRole("button", { name: /Approved by Ann Lee — download once/ });
  fireEvent.click(button);
  expect(assigned).toEqual(["/api/skill-downloads/r7/file"]);
  expect(await screen.findByText(/That used your approval/)).toBeTruthy();
  vi.unstubAllGlobals();
});

test("no skills yet, and the rail", async () => {
  fakeApi({ extra: skillsApi({ skills: [] }).handlers });
  renderApp("/skills");
  expect(await screen.findByText("No skills yet")).toBeTruthy();
  // The page's own "Agents" link and the rail's both stay in this app.
  const agents = screen.getAllByRole("link", { name: "Agents" });
  expect(agents.length).toBe(2);
  expect(agents.map((a) => a.getAttribute("href"))).toEqual(["/agents", "/agents"]);
  const studio = screen.getByRole("group", { name: "Studio" });
  expect(within(studio).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/agents", "/skills", "/connections", "/sandbox"]);
});
