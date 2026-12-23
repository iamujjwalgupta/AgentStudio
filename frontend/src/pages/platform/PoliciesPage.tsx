import { useState, type ReactNode } from "react";
import { usePlatformChange, usePlatformGet, type Outside, type PlatformPolicy, type PlatformPolicyPage } from "@/api/platform";
import { Choices, Field, Notice, Problem, Skeleton, domainList } from "@/components/bits";
import { typedUsd } from "./format";

/** What holds in every workspace. Each card is saved on its own, and applies from then on. */
export function PoliciesPage() {
  const page = usePlatformGet<PlatformPolicyPage>("/policy");
  const [said, setSaid] = useState("");
  const d = page.data;
  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Administration</div>
          <h1>Policies</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            What holds in every workspace. A workspace can be stricter, never looser. A change applies from the next sign-up, run
            or model call, and is recorded with what it was before.
          </p>
        </div>
      </header>
      {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
      {page.isError && <Problem>{page.error.message}</Problem>}
      {!d && page.isPending && <Skeleton />}
      {d && (
        <div className="sec-cards">
          <SignUps p={d.policy} say={setSaid} />
          <Spending p={d.policy} say={setSaid} />
          <Models p={d.policy} providers={d.providers} say={setSaid} />
          <OutsideRule which="mcp" title="MCP servers" note="Outside servers that give agents tools." rule={d.policy.mcp} own={d.installation.mcp} say={setSaid} />
          <OutsideRule which="a2a" title="Outside agents" note="Agents run by others that yours can ask for help." rule={d.policy.a2a} own={d.installation.a2a} say={setSaid} />
        </div>
      )}
    </div>
  );
}

type Say = (t: string) => void;

function PolicyCard({ id, title, body, valid = true, told, say, children }: {
  id: string;
  title: string;
  /** What to save, or null while it is as stored. */
  body: Partial<PlatformPolicy> | null;
  valid?: boolean;
  told: string;
  say: Say;
  children: ReactNode;
}) {
  const save = usePlatformChange<PlatformPolicyPage>();
  return (
    <section className="mb-card" aria-labelledby={id}>
      <h2 id={id}>{title}</h2>
      {children}
      <Problem>{save.error?.message}</Problem>
      <button
        className="btn btn-primary"
        style={{ marginTop: 14 }}
        aria-label={`Save: ${title}`}
        disabled={!body || !valid || save.isPending}
        onClick={() => body && save.mutate({ method: "PUT", path: "/policy", body }, { onSuccess: () => say(told) })}
      >
        {save.isPending ? "Saving…" : "Save"}
      </button>
    </section>
  );
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

function SignUps({ p, say }: { p: PlatformPolicy; say: Say }) {
  const [signUps, setSignUps] = useState(p.signUps);
  const [domains, setDomains] = useState(p.signUpDomains.join(", "));
  const [creators, setCreators] = useState(p.creators);
  const body = { signUps, signUpDomains: domainList(domains.toLowerCase()), creators };
  const stored = { signUps: p.signUps, signUpDomains: p.signUpDomains, creators: p.creators };
  return (
    <PolicyCard id="pol-signups" title="Joining" body={same(body, stored) ? null : body} told="Who may join is saved." say={say}>
      <span className="eyebrow id-label" style={{ marginTop: 0 }}>Who may create an account</span>
      <Choices
        label="Who may create an account"
        value={signUps}
        onChange={setSignUps}
        options={[
          { value: "open", title: "Anyone", note: "Each new account gets its own workspace." },
          { value: "domains", title: "People in some email domains", note: "Others need an invitation. Addresses are not checked by email, so treat this as a guide, not a guarantee." },
          { value: "invited", title: "Only people who are invited", note: "Workspace admins invite them, or their company's own sign-in lets them in." },
        ]}
      />
      {signUps === "domains" && (
        <div style={{ marginTop: 12 }}>
          <Field label="Email domains" hint="Separate them with commas.">
            <input className="input" value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="acme.com, acme.co.uk" />
          </Field>
        </div>
      )}
      <span className="eyebrow id-label">Who may create more workspaces</span>
      <Choices
        label="Who may create more workspaces"
        value={creators}
        onChange={setCreators}
        options={[
          { value: "admins", title: "Admins of a workspace", note: "As now: from the menu at the top of the sidebar." },
          { value: "platform", title: "Platform administrators only", note: "From the Workspaces page here." },
        ]}
      />
    </PolicyCard>
  );
}

function Spending({ p, say }: { p: PlatformPolicy; say: Say }) {
  const [text, setText] = useState(p.monthlyUsd === null ? "" : String(p.monthlyUsd));
  const typed = typedUsd(text);
  return (
    <PolicyCard
      id="pol-spend"
      title="Spending limit for each workspace"
      body={typed === p.monthlyUsd || typed === undefined ? null : { monthlyUsd: typed }}
      told="The spending limit is saved."
      say={say}
    >
      <Field label="Dollars a month" hint="What each workspace may spend on models. Leave it empty for no limit. A workspace can be given its own on its page.">
        <input className="input" style={{ maxWidth: 220 }} inputMode="decimal" value={text} onChange={(e) => setText(e.target.value)} placeholder="No limit" />
      </Field>
      {typed === undefined && <p className="mb-small">Enter an amount in dollars, such as 500 or 99.50.</p>}
    </PolicyCard>
  );
}

function Models({ p, providers, say }: { p: PlatformPolicy; providers: PlatformPolicyPage["providers"]; say: Say }) {
  const all = providers.map((x) => x.id);
  const [chosen, setChosen] = useState<string[]>(p.providers ?? all);
  const [models, setModels] = useState(p.models.join(", "));
  // Everything ticked means every provider, ones added later too.
  const body = { providers: chosen.length === all.length ? null : all.filter((x) => chosen.includes(x)), models: domainList(models) };
  const stored = { providers: p.providers, models: p.models };
  return (
    <PolicyCard id="pol-models" title="AI models" body={same(body, stored) ? null : body} valid={chosen.length > 0} told="The allowed models are saved." say={say}>
      <span className="eyebrow id-label" style={{ marginTop: 0 }}>Allowed providers</span>
      <div className="id-actions" style={{ gap: 16, marginBottom: 14 }}>
        {providers.map((x) => (
          <label key={x.id} style={{ display: "inline-flex", gap: 7, alignItems: "center", fontSize: 13.5 }}>
            <input
              type="checkbox"
              checked={chosen.includes(x.id)}
              onChange={(e) => setChosen((c) => (e.target.checked ? [...c, x.id] : c.filter((y) => y !== x.id)))}
            />
            {x.label}
          </label>
        ))}
      </div>
      {!chosen.length && <p className="mb-small">Keep at least one provider.</p>}
      <Field label="Allowed models" hint="Names separated by commas; * stands for anything, such as gemini-2.5-*. Leave it empty to allow every model. An agent set to any other model stops with an explanation until its model is changed.">
        <input className="input" value={models} onChange={(e) => setModels(e.target.value)} placeholder="Every model" />
      </Field>
    </PolicyCard>
  );
}

function OutsideRule({ which, title, note, rule, own, say }: {
  which: "mcp" | "a2a";
  title: string;
  note: string;
  rule: Outside;
  own: { off: boolean; hosts: string[] };
  say: Say;
}) {
  const [allow, setAllow] = useState(rule.allow);
  const [hosts, setHosts] = useState(rule.hosts.join(", "));
  const body: Outside = { allow, hosts: domainList(hosts.toLowerCase()) };
  return (
    <PolicyCard
      id={`pol-${which}`}
      title={title}
      body={same(body, { allow: rule.allow, hosts: rule.hosts }) ? null : { [which]: body }}
      told={`The rule for ${which === "mcp" ? "MCP servers" : "outside agents"} is saved.`}
      say={say}
    >
      <p className="mb-small" style={{ margin: "0 0 10px" }}>
        {note} Whatever is chosen here, a workspace admin still approves each one, and actions still wait for a person.
      </p>
      {own.off && <p className="id-warn" style={{ margin: "0 0 10px" }}>Switched off for this installation in its own settings, whatever is chosen here.</p>}
      {!own.off && own.hosts.length > 0 && (
        <p className="id-warn" style={{ margin: "0 0 10px" }}>This installation&rsquo;s own settings already allow only: {own.hosts.join(", ")}.</p>
      )}
      <Choices
        label={title}
        value={allow}
        onChange={setAllow}
        options={[
          { value: "any", title: "Any a workspace admin approves", note: "As now." },
          { value: "listed", title: "Only on the hosts I list", note: "Others can no longer be added or used, including ones already added." },
          { value: "off", title: "None", note: "Nobody can add or use one. Those already added stay listed, unused." },
        ]}
      />
      {allow === "listed" && (
        <div style={{ marginTop: 12 }}>
          <Field label="Allowed hosts" hint="Separate them with commas. *.acme.com allows every address under acme.com.">
            <input className="input" aria-label={`Allowed hosts for ${title}`} value={hosts} onChange={(e) => setHosts(e.target.value)} placeholder="mcp.acme.com, *.acme.com" />
          </Field>
        </div>
      )}
    </PolicyCard>
  );
}
