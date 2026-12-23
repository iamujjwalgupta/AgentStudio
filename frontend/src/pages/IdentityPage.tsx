import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import {
  useCheckProvider,
  useCreateScimToken,
  useDecideSupport,
  useRemoveIdentityPart,
  useSaveIdentity,
  useSupportAccess,
  useWorkspaceIdentity,
  type IdentityChange,
  type LinkedAccount,
  type ScimToken,
  type SupportRequest,
  type WorkspaceIdentity,
} from "@/api/identity";
import { useCurrentUser } from "@/app/RequireAuth";
import { Choices, CopyLine, Dialog, Field, Notice, Problem, Skeleton, Toggle, domainList, lineList } from "@/components/bits";
import { formatWhen } from "@/lib/format";

/**
 * Company sign-in: the workspace's identity provider, who may come in through it, the directory
 * that adds and removes people, and whether a platform administrator may read runs. The owner's
 * alone: whoever sets these decides who can be anyone here.
 */
export function IdentityPage() {
  const me = useCurrentUser();
  const identity = useWorkspaceIdentity(me.is_owner);
  const [said, setSaid] = useState("");
  const { hash } = useLocation();
  const loaded = Boolean(identity.data);
  useEffect(() => {
    if (loaded && hash) document.getElementById(hash.slice(1))?.scrollIntoView?.({ block: "start" });
  }, [loaded, hash]);

  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Company sign-in</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Let people sign in with your company&rsquo;s own accounts, and let your directory add and remove them. Each
            change is kept in the audit trail.
          </p>
        </div>
      </header>
      {!me.is_owner ? (
        <div className="mb-empty-invites">Only the workspace owner can see or change how people sign in.</div>
      ) : (
        <>
          {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
          {identity.isError && <Problem>{identity.error.message}</Problem>}
          {identity.isPending && <Skeleton />}
          {identity.data && (
            <div className="sec-cards">
              {!identity.data.available && (
                <p className="id-warn" style={{ margin: 0 }}>
                  Company sign-in is switched off for this installation. You can prepare the settings; nobody can use them yet.
                </p>
              )}
              <ProviderCard now={identity.data} say={setSaid} />
              <PeopleCard now={identity.data} say={setSaid} />
              <DirectoryCard now={identity.data} say={setSaid} timezone={me.timezone} />
              <LinkedCard linked={identity.data.linked} say={setSaid} timezone={me.timezone} />
              <SupportCard say={setSaid} timezone={me.timezone} />
            </div>
          )}
        </>
      )}
    </div>
  );
}

type Card = { now: WorkspaceIdentity; say: (text: string) => void };

function ProviderCard({ now, say }: Card) {
  const s = now.settings;
  const save = useSaveIdentity();
  const check = useCheckProvider();
  const stored = { signInName: s.signInName ?? "", issuer: s.issuer ?? "", clientId: s.clientId ?? "", clientSecret: "" };
  const [form, setForm] = useState(stored);
  const [asking, setAsking] = useState<"required" | "off" | null>(null);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const changed = (Object.keys(form) as (keyof typeof form)[]).some((k) => form[k].trim() !== stored[k]);
  const ready = Boolean(s.signInName && s.issuer && s.clientId);

  const send = (body: IdentityChange, told: string) =>
    save.mutate(body, {
      onSuccess: (after) => {
        setAsking(null);
        if ("issuer" in body)
          setForm({
            signInName: after.settings.signInName ?? "",
            issuer: after.settings.issuer ?? "",
            clientId: after.settings.clientId ?? "",
            clientSecret: "",
          });
        say(told);
      },
    });

  return (
    <section className="mb-card" aria-labelledby="id-provider">
      <div className="id-card-head">
        <h2 id="id-provider">Your identity provider</h2>
        <span className={`id-chip ${s.enabled ? "ok" : ""}`}>{s.enabled ? (s.required ? "On, required" : "On") : "Off"}</span>
      </div>
      <p className="mb-small" style={{ margin: "0 0 12px" }}>
        Works with any provider that supports OpenID Connect, such as Microsoft Entra ID, Okta or Google Workspace. Create an
        application there, give it this redirect address, and enter what it gives you below.
      </p>
      <div className="id-field">
        <span className="eyebrow">Redirect address</span>
        <CopyLine value={now.redirect} label="redirect address" />
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          const { clientSecret, ...rest } = form;
          send({ ...rest, ...(clientSecret.trim() ? { clientSecret } : {}) }, "Identity provider saved.");
        }}
      >
        <div className="id-two">
          <Field label="Sign-in name" hint="People type this on the sign-in page. Letters, numbers and hyphens.">
            <input className="input" value={form.signInName} onChange={set("signInName")} placeholder="acme-finance" maxLength={48} />
          </Field>
          <Field label="Issuer" hint="The provider's own web address, starting with https://.">
            <input className="input" value={form.issuer} onChange={set("issuer")} placeholder="https://login.example.com" maxLength={500} />
          </Field>
          <Field label="Client ID">
            <input className="input" value={form.clientId} onChange={set("clientId")} maxLength={500} autoComplete="off" />
          </Field>
          <Field label="Client secret" hint={s.hasSecret ? "Stored encrypted and never shown. Leave empty to keep it." : "Stored encrypted and never shown again."}>
            <input
              className="input"
              type="password"
              value={form.clientSecret}
              onChange={set("clientSecret")}
              placeholder={s.hasSecret ? "Stored" : ""}
              autoComplete="new-password"
            />
          </Field>
        </div>
        <div className="id-actions">
          <button className="btn btn-primary" disabled={!changed || save.isPending}>
            {save.isPending ? "Saving…" : "Save"}
          </button>
          <button type="button" className="btn" disabled={!form.issuer.trim() || check.isPending} onClick={() => check.mutate(form.issuer.trim())}>
            {check.isPending ? "Checking…" : "Check the issuer"}
          </button>
          {check.isSuccess && <span className="mb-small" style={{ margin: 0 }} role="status">An identity provider answers there.</span>}
        </div>
      </form>
      <Problem>{(!asking && save.error?.message) || check.error?.message}</Problem>
      <div className="ab-toggles two">
        <Toggle
          title="Let people sign in this way"
          note={ready ? "Beside their password, unless you require it." : "Save the sign-in name, issuer and client ID first."}
          on={s.enabled}
          disabled={save.isPending || (!s.enabled && !ready)}
          onChange={(on) => (on ? send({ enabled: true }, "Company sign-in is on.") : setAsking("off"))}
        />
        <Toggle
          title="Require it for everyone but you"
          note="Passwords no longer open this workspace. Yours still does, in case the provider stops working."
          on={s.required}
          disabled={save.isPending || !s.enabled}
          onChange={(on) => (on ? setAsking("required") : send({ required: false }, "Passwords open this workspace again."))}
        />
      </div>
      {now.signInLink && (
        <div className="id-field" style={{ margin: "14px 0 0" }}>
          <span className="eyebrow">Link to share with your people</span>
          <CopyLine value={now.signInLink} label="sign-in link" />
        </div>
      )}
      {asking && (
        <Dialog
          kicker="Company sign-in"
          title={asking === "off" ? "Switch company sign-in off?" : "Require company sign-in?"}
          send={asking === "off" ? "Switch it off" : "Require it"}
          danger={asking === "off"}
          busy={save.isPending}
          error={save.error?.message}
          onClose={() => {
            setAsking(null);
            save.reset();
          }}
          onSend={() =>
            asking === "off"
              ? send({ enabled: false, required: false }, "Company sign-in is off. Everyone who came in through it is signed out.")
              : send({ required: true }, "Company sign-in is now required.")
          }
        >
          <p className="help">
            {asking === "off"
              ? "Everyone who came in through it is signed out now. People with no password of their own cannot sign in until it is on again."
              : "Anyone signed in with a password has to sign in again through your provider before they can open this workspace. Try it with your own account first."}
          </p>
        </Dialog>
      )}
    </section>
  );
}

const ROLES = [
  { key: "admin", label: "Groups that make admins" },
  { key: "approver", label: "Groups that make approvers" },
  { key: "builder", label: "Groups that make builders" },
] as const;

function PeopleCard({ now, say }: Card) {
  const s = now.settings;
  const save = useSaveIdentity();
  const stored = {
    letIn: s.letIn,
    domains: s.domains.join(", "),
    defaultRole: s.defaultRole,
    trustEmail: s.trustEmail,
    groupsClaim: s.groupsClaim,
    admin: s.roleGroups.admin.join("\n"),
    approver: s.roleGroups.approver.join("\n"),
    builder: s.roleGroups.builder.join("\n"),
  };
  const [form, setForm] = useState(stored);
  const put = (part: Partial<typeof form>) => setForm((f) => ({ ...f, ...part }));
  const changed = JSON.stringify(form) !== JSON.stringify(stored);
  return (
    <section className="mb-card" aria-labelledby="id-people">
      <h2 id="id-people">Who comes in, and as what</h2>
      <Choices
        label="Who may come in"
        value={form.letIn}
        onChange={(letIn) => put({ letIn })}
        options={[
          { value: "members", title: "Members and invited people", note: "Everyone else is refused, even with a company account." },
          { value: "domains", title: "Anyone with an address in your email domains", note: "They join the first time they sign in." },
        ]}
      />
      <div className="id-two" style={{ marginTop: 14 }}>
        <Field label="Your email domains" hint="Separate them with commas. With any listed, other addresses are refused.">
          <input className="input" value={form.domains} onChange={(e) => put({ domains: e.target.value })} placeholder="acme.com" />
        </Field>
        <Field label="New people start as" hint="Unless a group below gives them another role.">
          <select
            className="input"
            value={form.defaultRole}
            onChange={(e) => put({ defaultRole: e.target.value as "builder" | "approver" })}
          >
            <option value="builder">Builder</option>
            <option value="approver">Approver</option>
          </select>
        </Field>
      </div>
      <div className="id-three">
        {ROLES.map((r) => (
          <Field key={r.key} label={r.label} hint="One per line, as your provider or directory names them.">
            <textarea className="input" value={form[r.key]} onChange={(e) => put({ [r.key]: e.target.value })} />
          </Field>
        ))}
      </div>
      <p className="mb-small" style={{ margin: "0 0 12px" }}>
        Someone in several groups gets the highest role: admin, then approver, then builder. With groups listed, roles follow
        them each time a person signs in or the directory changes. Your own access never changes.
      </p>
      <div className="id-two">
        <Field label="Groups are sent as" hint="The name of the claim. Most providers use groups.">
          <input className="input" value={form.groupsClaim} onChange={(e) => put({ groupsClaim: e.target.value })} />
        </Field>
        <div>
          <Toggle
            title="Accept addresses the provider has not confirmed"
            note="Only if your company gives out these addresses itself. Microsoft Entra ID usually needs this."
            on={form.trustEmail}
            onChange={(trustEmail) => put({ trustEmail })}
          />
        </div>
      </div>
      <Problem>{save.error?.message}</Problem>
      <button
        className="btn btn-primary"
        disabled={!changed || save.isPending}
        onClick={() =>
          save.mutate(
            {
              letIn: form.letIn,
              domains: domainList(form.domains),
              defaultRole: form.defaultRole,
              trustEmail: form.trustEmail,
              groupsClaim: form.groupsClaim,
              roleGroups: { admin: lineList(form.admin), approver: lineList(form.approver), builder: lineList(form.builder) },
            },
            {
              onSuccess: ({ settings: a }) => {
                put({
                  domains: a.domains.join(", "),
                  groupsClaim: a.groupsClaim,
                  admin: a.roleGroups.admin.join("\n"),
                  approver: a.roleGroups.approver.join("\n"),
                  builder: a.roleGroups.builder.join("\n"),
                });
                say("Who may come in, and their roles, are saved.");
              },
            },
          )
        }
      >
        {save.isPending ? "Saving…" : "Save"}
      </button>
    </section>
  );
}

function DirectoryCard({ now, say, timezone }: Card & { timezone: string }) {
  const { address, tokens } = now.directory;
  const make = useCreateScimToken();
  const revoke = useRemoveIdentityPart("scim-tokens");
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [revoking, setRevoking] = useState<ScimToken | null>(null);
  const close = () => {
    setCreating(false);
    setName("");
    make.reset();
  };
  return (
    <section className="mb-card" aria-labelledby="id-directory">
      <div className="id-card-head">
        <h2 id="id-directory">Your directory adds and removes people</h2>
        <button className="btn btn-sm" onClick={() => setCreating(true)}>
          + Create token
        </button>
      </div>
      <p className="mb-small" style={{ margin: "0 0 12px" }}>
        With SCIM, your directory creates people here, puts them in groups, and takes their access away the moment they leave.
        What they made stays in the workspace. Give the directory this address and a token.
      </p>
      <CopyLine value={address} label="directory address" />
      {tokens.length > 0 && (
        <ul className="id-list" style={{ marginTop: 10 }}>
          {tokens.map((t) => (
            <li key={t.id}>
              <div className="grow">
                <b>{t.name}</b>
                <span>
                  <code>{t.prefix}…</code> · created by {t.createdByName} on {formatWhen(t.createdAt, timezone)} ·{" "}
                  {t.lastUsedAt ? `last used ${formatWhen(t.lastUsedAt, timezone)}` : "not used yet"}
                </span>
              </div>
              <button className="btn btn-sm btn-ghost btn-danger" onClick={() => setRevoking(t)}>
                Revoke
              </button>
            </li>
          ))}
        </ul>
      )}
      {creating &&
        (make.data ? (
          <Dialog kicker="Directory token" title="Copy the token now" onClose={close}>
            <p className="help">It won&rsquo;t be shown again. Whoever has it can add and remove people in this workspace.</p>
            <CopyLine value={make.data.token} label="token" />
          </Dialog>
        ) : (
          <Dialog
            kicker="Directory token"
            title="Create a token"
            send="Create token"
            disabled={!name.trim()}
            busy={make.isPending}
            error={make.error?.message}
            onClose={close}
            onSend={() => make.mutate(name.trim())}
          >
            <Field label="Name" hint="The directory it is for.">
              <input className="input" autoFocus value={name} maxLength={80} placeholder="e.g. Entra ID" onChange={(e) => setName(e.target.value)} />
            </Field>
          </Dialog>
        ))}
      {revoking && (
        <Dialog
          kicker="Directory token"
          title={`Revoke “${revoking.name}”?`}
          send="Revoke token"
          danger
          busy={revoke.isPending}
          error={revoke.error?.message}
          onClose={() => {
            setRevoking(null);
            revoke.reset();
          }}
          onSend={() =>
            revoke.mutate(revoking.id, {
              onSuccess: () => {
                say(`Revoked “${revoking.name}”. The directory can no longer use it.`);
                setRevoking(null);
              },
            })
          }
        >
          <p className="help">The directory stops adding and removing people here until it has a new one. Nobody loses access now.</p>
        </Dialog>
      )}
    </section>
  );
}

function LinkedCard({ linked, say, timezone }: { linked: LinkedAccount[]; say: (t: string) => void; timezone: string }) {
  const unlink = useRemoveIdentityPart("identity/links");
  const [asking, setAsking] = useState<LinkedAccount | null>(null);
  return (
    <section className="mb-card" aria-labelledby="id-linked">
      <h2 id="id-linked">Connected accounts</h2>
      {!linked.length ? (
        <p className="mb-small" style={{ margin: 0 }}>
          Nobody has signed in through your provider yet. People appear here the first time they do.
        </p>
      ) : (
        <ul className="id-list">
          {linked.map((l) => (
            <li key={l.id}>
              <div className="grow">
                <b>{l.name}</b>
                <span>
                  {l.email}
                  {l.lastUsedAt ? ` · last signed in ${formatWhen(l.lastUsedAt, timezone)}` : ""}
                </span>
              </div>
              <button className="btn btn-sm btn-ghost btn-danger" onClick={() => setAsking(l)}>
                Disconnect
              </button>
            </li>
          ))}
        </ul>
      )}
      {asking && (
        <Dialog
          kicker="Company sign-in"
          title={`Disconnect ${asking.name}?`}
          send="Disconnect"
          danger
          busy={unlink.isPending}
          error={unlink.error?.message}
          onClose={() => {
            setAsking(null);
            unlink.reset();
          }}
          onSend={() =>
            unlink.mutate(asking.id, {
              onSuccess: () => {
                say(`${asking.name}'s company account is disconnected.`);
                setAsking(null);
              },
            })
          }
        >
          <p className="help">
            They are signed out of the sessions that came through it. They stay a member, and can connect again by signing in
            with your company. To end their access, remove them in Members or in your directory.
          </p>
        </Dialog>
      )}
    </section>
  );
}

export const SUPPORT_STATUS: Record<SupportRequest["status"], [string, string]> = {
  requested: ["Waiting for a decision", "wait"],
  approved: ["Allowed", "ok"],
  declined: ["Refused", ""],
  ended: ["Ended", ""],
  expired: ["Ran out", ""],
};

function SupportCard({ say, timezone }: { say: (t: string) => void; timezone: string }) {
  const support = useSupportAccess(true);
  const decide = useDecideSupport();
  const [hours, setHours] = useState(24);
  const requests = support.data?.requests ?? [];
  return (
    <section className="mb-card" id="support" aria-labelledby="id-support">
      <h2 id="id-support">Letting a platform administrator read runs</h2>
      <p className="mb-small" style={{ margin: "0 0 10px" }}>
        The people who run this platform see your workspace&rsquo;s name, its members and what it spends, never what is in it.
        If you ask for help with a run, they can ask you to let them read runs for a while. Every run they open is in your audit
        trail.
      </p>
      <Problem>{decide.error?.message || support.error?.message}</Problem>
      {support.data && !requests.length && <p className="mb-small" style={{ margin: 0 }}>Nobody has asked.</p>}
      <ul className="id-list">
        {requests.map((r) => {
          const [label, tone] = SUPPORT_STATUS[r.status];
          return (
            <li key={r.id}>
              <div className="grow">
                <b>
                  {r.requestedBy} <span className={`id-chip ${tone}`}>{label}</span>
                </b>
                <span>
                  {r.reason} · asked {formatWhen(r.createdAt, timezone)}
                  {r.status === "approved" && r.expiresAt ? ` · until ${formatWhen(r.expiresAt, timezone)}` : ""}
                  {r.decidedBy ? ` · decided by ${r.decidedBy}` : ""}
                </span>
              </div>
              {r.status === "requested" && (
                <div className="id-actions">
                  <select className="input" style={{ width: 110 }} aria-label="For how long" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
                    <option value={1}>1 hour</option>
                    <option value={24}>1 day</option>
                    <option value={168}>7 days</option>
                  </select>
                  <button
                    className="btn btn-sm btn-primary"
                    disabled={decide.isPending}
                    onClick={() =>
                      decide.mutate({ id: r.id, action: "approve", hours }, { onSuccess: () => say(`${r.requestedBy} can now read this workspace's runs.`) })
                    }
                  >
                    Allow
                  </button>
                  <button
                    className="btn btn-sm"
                    disabled={decide.isPending}
                    onClick={() => decide.mutate({ id: r.id, action: "decline" }, { onSuccess: () => say("Request refused.") })}
                  >
                    Refuse
                  </button>
                </div>
              )}
              {r.status === "approved" && (
                <button
                  className="btn btn-sm btn-danger"
                  disabled={decide.isPending}
                  onClick={() => decide.mutate({ id: r.id, action: "end" }, { onSuccess: () => say(`${r.requestedBy} can no longer read runs.`) })}
                >
                  End now
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
