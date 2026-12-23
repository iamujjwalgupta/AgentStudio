import { useState } from "react";
import type { MaskKind, SecuritySettings } from "@/api/client";
import { useSaveSecurity, useSecurity } from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";
import { CheckIcon } from "@/components/icons";

/**
 * Security: what the workspace's owner and admins decide for everyone in it: who changes
 * connections and apps, what every run masks, and what a run may open after reading text that
 * tries to instruct it. Each change is saved as it is made, and is in the audit trail.
 */

const AREAS: { key: "connections" | "apps"; title: string; note: string }[] = [
  { key: "connections", title: "Connections", note: "Adding, editing and removing them, and the keys they hold" },
  { key: "apps", title: "Apps", note: "Adding, editing, ordering and removing the apps everyone sees" },
];

const MASKS: { key: MaskKind; title: string; note: string }[] = [
  { key: "cards", title: "Card numbers", note: "Real ones, by their check digit → •••• 1234" },
  { key: "credentials", title: "Passwords and keys", note: "API keys, tokens, private keys, passwords" },
  { key: "national_ids", title: "National ID numbers", note: "US Social Security, Aadhaar, UK National Insurance" },
  { key: "phones", title: "Phone numbers", note: "Leave off if your agents call or message people" },
  { key: "emails", title: "Email addresses", note: "Leave off if your agents send email" },
];

export function SecurityPage() {
  const me = useCurrentUser();
  const settings = useSecurity(me.can_manage_members);
  const save = useSaveSecurity();
  const [saved, setSaved] = useState("");

  const change = (body: Partial<SecuritySettings>, said: string) => {
    setSaved("");
    save.mutate(body, { onSuccess: () => setSaved(said) });
  };
  const s = settings.data;
  const busy = save.isPending;

  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Security</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Rules for the whole workspace. No agent or builder can switch them off, and each change is kept in the audit trail.
          </p>
        </div>
      </header>

      {!me.can_manage_members ? (
        <div className="mb-empty-invites">Only the workspace owner and admins can see or change its security settings.</div>
      ) : (
        <>
          {saved && (
            <div className="mb-notice" role="status">
              <CheckIcon size={13} /> <span className="grow">{saved}</span>
            </div>
          )}
          {(save.isError || (settings.isError && !s)) && (
            <div className="error" role="alert" style={{ marginBottom: 12 }}>
              {save.error?.message || "The security settings could not be loaded."}
            </div>
          )}
          {!s && !settings.isError && (
            <div className="mb-skel" aria-hidden="true">
              <span />
              <span />
            </div>
          )}
          {s && (
            <div className="sec-cards">
              <section className="mb-card" aria-labelledby="sec-access">
                <h2 id="sec-access">Who may change connections and apps</h2>
                {AREAS.map((a) => (
                  <label key={a.key} className="sec-row">
                    <span>
                      <b>{a.title}</b>
                      <span>{a.note}</span>
                    </span>
                    <select
                      className="input"
                      aria-label={`Who may change ${a.title.toLowerCase()}`}
                      value={s.access[a.key]}
                      disabled={busy}
                      onChange={(e) =>
                        change(
                          { access: { [a.key]: e.target.value } as SecuritySettings["access"] },
                          `${a.title}: ${e.target.value === "admins" ? "only admins" : "admins and builders"} may change them.`,
                        )
                      }
                    >
                      <option value="admins">Admins only</option>
                      <option value="builders">Admins and builders</option>
                    </select>
                  </label>
                ))}
                <p className="mb-small">Everyone can still use them and test a connection.</p>
              </section>

              <section className="mb-card" aria-labelledby="sec-mask">
                <h2 id="sec-mask">Masked in every run</h2>
                <div className="ab-toggles">
                  {MASKS.map((m) => (
                    <label key={m.key} className={`ab-toggle ${s.masking[m.key] ? "on" : ""}`}>
                      <span className="ab-switch small">
                        <input
                          type="checkbox"
                          aria-label={m.title}
                          checked={s.masking[m.key]}
                          disabled={busy}
                          onChange={(e) =>
                            change(
                              { masking: { [m.key]: e.target.checked } as SecuritySettings["masking"] },
                              `${m.title} ${e.target.checked ? "are now masked" : "are no longer masked"} in new runs.`,
                            )
                          }
                        />
                        <span className="track" />
                      </span>
                      <span>
                        <b>{m.title}</b>
                        <span>{m.note}</span>
                      </span>
                    </label>
                  ))}
                </div>
                <p className="mb-small">
                  Hidden from the model, the answer and the run's steps, for runs started from now on. An action waiting for
                  approval is shown exactly as it would be carried out. Tables and files a run builds straight from a database
                  are not masked. An agent can mask more in its own settings.
                </p>
              </section>

              <section className="mb-card" aria-labelledby="sec-inject">
                <h2 id="sec-inject">When a page or file tries to give an agent instructions</h2>
                <p className="mb-small" style={{ marginTop: 0, marginBottom: 10 }}>
                  Whatever agents read is treated as data, and the run and its approver are warned. Actions that change
                  something always wait for a person.
                </p>
                <label className={`ab-toggle ${s.urlsAfterWarning === "given" ? "on" : ""}`}>
                  <span className="ab-switch small">
                    <input
                      type="checkbox"
                      aria-label="Then open only web addresses the run was given"
                      checked={s.urlsAfterWarning === "given"}
                      disabled={busy}
                      onChange={(e) =>
                        change(
                          { urlsAfterWarning: e.target.checked ? "given" : "any" },
                          e.target.checked
                            ? "After a warning, new runs open only addresses they were given."
                            : "After a warning, new runs may still open any address.",
                        )
                      }
                    />
                    <span className="track" />
                  </span>
                  <span>
                    <b>Then open only web addresses the run was given</b>
                    <span>So it cannot carry data out in an address made up for the purpose. Recommended.</span>
                  </span>
                </label>
              </section>
            </div>
          )}
        </>
      )}
    </div>
  );
}
