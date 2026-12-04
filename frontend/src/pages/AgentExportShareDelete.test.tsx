import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { AgentRow, ExportBundle } from "@/api/client";
import { AGENTS, listApi, row } from "@/test/agents";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

// Export, share and delete from the Agents list's row menu.

const bundleFor = (target: string, runtime: string): ExportBundle => ({
  agentName: "Invoice matcher",
  slug: "invoice-matcher",
  version: 2,
  target: target as ExportBundle["target"],
  runtime: runtime as ExportBundle["runtime"],
  files: [
    { path: "README.md", language: "markdown", description: "What the package does", content: "# Invoice matcher" },
    { path: "runner.mjs", language: "javascript", description: "The agent", content: `// runner for ${target}/${runtime}` },
  ],
  requiredEnvVars: [
    { key: "GEMINI_API_KEY", description: "Gemini key", hint: "AIza", required: true },
    { key: "GEMINI_MODEL", description: "Model", hint: "gemini-2.5-flash", required: false },
  ],
  deployCommand: `deploy ${target} ${runtime}`,
  actions: [
    { id: "sql_query", label: "Query a database", gate: "auto", works: true, note: "Read-only.", env: [] },
    { id: "post_message", label: "Post to Slack", gate: "approval", works: true, note: "", env: [] },
    { id: "read_document", label: "Read an uploaded document", gate: "auto", works: false, note: "Stays here.", env: [] },
  ],
  skills: [{ label: "Matching rules", included: false }],
  notCarried: ["Run history, the audit trail and usage limits."],
  call: { inputs: [{ key: "bank_file", label: "Bank file", required: true }], rateLimitRpm: 60, dlp: false },
});

const openMenu = async (name: string) => {
  fireEvent.click(await screen.findByRole("button", { name: `More actions for ${name}` }));
  return screen.getByRole("menu");
};

test("export previews the package for each platform and downloads it as a zip", async () => {
  const asked: string[] = [];
  fakeApi({
    extra: {
      ...listApi(),
      "GET /api/agents/a1/export": (_init, url) => {
        asked.push(`${url.searchParams.get("target")}/${url.searchParams.get("runtime")}/${url.searchParams.get("format")}`);
        return { body: { bundle: bundleFor(url.searchParams.get("target")!, url.searchParams.get("runtime")!) } };
      },
    },
  });
  renderApp("/agents");
  fireEvent.click(within(await openMenu("Invoice matcher")).getByRole("menuitem", { name: /Export to cloud/ }));
  const dialog = screen.getByRole("dialog", { name: "Invoice matcher" });
  expect(await within(dialog).findByText(/Version 2, the published one/)).toBeTruthy();
  expect(asked).toEqual(["gcp/container/json"]);

  // What it can do, and that approval still applies.
  const pill = (label: string) => within(dialog).getByText(label).parentElement!.querySelector(".ex-pill")!.textContent;
  expect(pill("Query a database")).toBe("Runs by itself");
  expect(pill("Post to Slack")).toBe("Waits for approval");
  expect(pill("Read an uploaded document")).toBe("Not included");
  expect(within(dialog).getByText("Approval still applies.")).toBeTruthy();
  expect(within(dialog).getByText(/Only workspace admins can export skill instructions/)).toBeTruthy();
  expect(within(dialog).getByText("GEMINI_API_KEY")).toBeTruthy();
  expect(within(dialog).getByText(/Plus 1 optional/)).toBeTruthy();
  const download = within(dialog).getByRole("link", { name: /Download .zip/ });
  expect(download.getAttribute("href")).toBe("/api/agents/a1/export?target=gcp&runtime=container&format=zip");

  // AWS offers two runtimes; choosing Lambda asks again.
  fireEvent.click(within(dialog).getByRole("radio", { name: /AWS/ }));
  await waitFor(() => expect(asked).toContain("aws/container/json"));
  fireEvent.click(within(dialog).getByRole("button", { name: "Function (Lambda)" }));
  await waitFor(() =>
    expect(within(dialog).getByRole("link", { name: /Download .zip/ }).getAttribute("href")).toBe(
      "/api/agents/a1/export?target=aws&runtime=serverless&format=zip",
    ),
  );
  // Docker has one way to run, so the choice goes back to a container.
  fireEvent.click(within(dialog).getByRole("radio", { name: /Docker/ }));
  expect(within(dialog).queryByText("Run it as")).toBeNull();
  await waitFor(() => expect(asked).toContain("docker/container/json"));

  // Look inside: the runner is shown first.
  fireEvent.click(within(dialog).getByText(/Look inside: 2 files/));
  expect(await within(dialog).findByText("// runner for docker/container")).toBeTruthy();

  // Calling it: this app's own invoke address (the test page is at jsdom's default origin).
  fireEvent.click(within(dialog).getByRole("tab", { name: "Call it through Agent Studio" }));
  expect(within(dialog).getByText(`POST ${window.location.origin}/api/v1/agents/a1/invoke`)).toBeTruthy();
  expect(within(dialog).getByRole("link", { name: "Open its run form" }).getAttribute("href")).toBe(
    "/agents/a1/run",
  );
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("share sends the offer and says where it went", async () => {
  const posted: unknown[] = [];
  fakeApi({
    extra: {
      ...listApi(),
      "POST /api/shares": (init) => {
        const body = JSON.parse(String(init?.body));
        posted.push(body);
        if (body.email === "nobody@example.test") {
          return { status: 404, body: { detail: "No one with that email address has an account. They need to sign up first." } };
        }
        return { body: { ok: true, id: "s1", to: { name: "Cat", org: "Cat Co" } } };
      },
    },
  });
  renderApp("/agents");
  fireEvent.click(within(await openMenu("Close checker")).getByRole("menuitem", { name: /Share/ }));
  const dialog = screen.getByRole("dialog", { name: "Send “Close checker”" });
  const send = within(dialog).getByRole("button", { name: "Send" }) as HTMLButtonElement;
  expect(send.disabled).toBe(true);
  fireEvent.change(within(dialog).getByPlaceholderText("colleague@example.com"), { target: { value: "nobody@example.test" } });
  fireEvent.click(send);
  expect(await within(dialog).findByText(/No one with that email address has an account/)).toBeTruthy();

  fireEvent.change(within(dialog).getByPlaceholderText("colleague@example.com"), { target: { value: "cat@example.test" } });
  fireEvent.change(within(dialog).getByPlaceholderText("Why you are sending it"), { target: { value: "for month end" } });
  fireEvent.keyDown(within(dialog).getByPlaceholderText("Why you are sending it"), { key: "Enter" });
  expect((await within(dialog).findByRole("status")).textContent).toBe(
    "Sent to Cat at Cat Co. It waits there until they accept it.",
  );
  expect(posted.at(-1)).toEqual({ agentId: "a2", email: "cat@example.test", note: "for month end" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("delete asks for the password, then removes the agent", async () => {
  let agents: AgentRow[] = AGENTS;
  const sent: unknown[] = [];
  fakeApi({
    extra: {
      "GET /api/agents/list": (init, url) => listApi(agents)["GET /api/agents/list"](init, url),
      "DELETE /api/agents/a1": (init) => {
        const { password } = JSON.parse(String(init?.body));
        sent.push(password);
        if (password !== "right-password") return { status: 403, body: { detail: "That password is not correct." } };
        agents = agents.filter((a) => a.id !== "a1");
        return { body: { ok: true, name: "Invoice matcher" } };
      },
    },
  });
  renderApp("/agents");
  fireEvent.click(within(await openMenu("Invoice matcher")).getByRole("menuitem", { name: /Delete/ }));
  const dialog = screen.getByRole("dialog", { name: "Delete “Invoice matcher”?" });
  expect(dialog.textContent).toContain("Retiring is almost always what you want.");
  expect(dialog.textContent).toContain("its 1 published version history and its 4 runs");
  const confirm = within(dialog).getByRole("button", { name: "Delete agent" }) as HTMLButtonElement;
  expect(confirm.disabled).toBe(true);

  const password = within(dialog).getByPlaceholderText("Re-enter your password to confirm");
  fireEvent.change(password, { target: { value: "wrong" } });
  fireEvent.click(confirm);
  expect(await within(dialog).findByText("That password is not correct.")).toBeTruthy();

  fireEvent.change(password, { target: { value: "right-password" } });
  fireEvent.keyDown(password, { key: "Enter" });
  expect((await screen.findByRole("status")).textContent).toContain("Deleted “Invoice matcher”, with its versions and runs.");
  expect(sent).toEqual(["wrong", "right-password"]);
  expect(screen.queryByRole("dialog")).toBeNull();
  await waitFor(() => expect(screen.queryByText("Matches invoices to POs")).toBeNull());
});

test("delete is listed for everyone but only usable by those allowed", async () => {
  const builder = { ...ANN, id: "u-bob", role: "builder", is_owner: false, can_publish: false, permissions: [] };
  fakeApi({
    me: builder,
    extra: listApi([
      row({ id: "p1", name: "Live one", owner_id: "u-bob" }),
      row({ id: "d1", name: "Bob's draft", status: "draft", published_ver: null, owner_id: "u-bob" }),
      row({ id: "d2", name: "Ann's draft", status: "draft", published_ver: null, owner_id: "u-1" }),
    ]),
  });
  renderApp("/agents");
  const item = (menu: HTMLElement) => within(menu).getByRole("menuitem", { name: /Delete/ }) as HTMLButtonElement;

  let menu = await openMenu("Live one");
  expect(item(menu).disabled).toBe(true);
  expect(item(menu).title).toBe("Only an admin can delete an agent that has been published. Retire it instead.");
  expect(within(menu).getByText("Published: only an admin can delete")).toBeTruthy();

  menu = await openMenu("Ann's draft");
  expect(item(menu).disabled).toBe(true);
  expect(within(menu).getByText("Only its creator or an admin can delete")).toBeTruthy();

  menu = await openMenu("Bob's draft");
  expect(item(menu).disabled).toBe(false);
});
