import { useState } from "react";
import { usePlatformChange, usePlatformGet, type PlatformAdmins } from "@/api/platform";
import { Dialog, Field, Notice, Problem, Skeleton } from "@/components/bits";
import { formatWhen } from "@/lib/format";
import { HERE } from "./format";

/** Who runs the platform. A role of its own: no workspace gives it, and it opens no workspace. */
export function AdminsPage() {
  const list = usePlatformGet<PlatformAdmins>("/admins");
  const change = usePlatformChange();
  const [adding, setAdding] = useState(false);
  const [email, setEmail] = useState("");
  const [removing, setRemoving] = useState<PlatformAdmins["admins"][number] | null>(null);
  const [said, setSaid] = useState("");
  const close = () => {
    setAdding(false);
    setRemoving(null);
    setEmail("");
    change.reset();
  };
  const dialog = { kicker: "Platform administrators", busy: change.isPending, error: change.error?.message, onClose: close };
  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Administration</div>
          <h1>Administrators</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            They manage workspaces, people and policies. The role does not let them into a workspace they are not a member of.
          </p>
        </div>
        <button className="btn btn-primary" onClick={() => setAdding(true)}>
          + Add administrator
        </button>
      </header>
      {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
      {list.isError && <Problem>{list.error.message}</Problem>}
      {list.isPending && <Skeleton />}
      {list.data && (
        <section className="mb-card" style={{ maxWidth: 920 }} aria-label="Administrators">
          <ul className="id-list">
            {list.data.admins.map((a) => (
              <li key={a.id}>
                <div className="grow">
                  <b>
                    {a.name} {a.id === list.data.me && <span className="id-chip">You</span>}
                  </b>
                  <span>
                    {a.email} · added by {a.grantedBy} on {formatWhen(a.grantedAt, HERE)}
                  </span>
                </div>
                {list.data.admins.length > 1 && (
                  <button className="btn btn-sm btn-ghost btn-danger" onClick={() => setRemoving(a)}>
                    Remove
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      {adding && (
        <Dialog
          {...dialog}
          title="Add an administrator"
          send="Add administrator"
          disabled={!email.trim()}
          onSend={() =>
            change.mutate(
              { method: "POST", path: "/admins", body: { email: email.trim() } },
              {
                onSuccess: () => {
                  setSaid(`${email.trim()} is now a platform administrator.`);
                  close();
                },
              },
            )
          }
        >
          <p className="help">They can suspend any workspace and change every policy. They need an account with a password of its own.</p>
          <Field label="Email">
            <input className="input" type="email" autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
        </Dialog>
      )}
      {removing && (
        <Dialog
          {...dialog}
          title={removing.id === list.data?.me ? "Stop being an administrator?" : `Remove ${removing.name} as an administrator?`}
          send="Remove"
          danger
          onSend={() =>
            change.mutate(
              { method: "DELETE", path: `/admins/${removing.id}` },
              {
                onSuccess: () => {
                  setSaid(`${removing.name} is no longer a platform administrator.`);
                  close();
                },
              },
            )
          }
        >
          <p className="help">These pages close for them at once. Their account and workspaces stay as they are.</p>
        </Dialog>
      )}
    </div>
  );
}
