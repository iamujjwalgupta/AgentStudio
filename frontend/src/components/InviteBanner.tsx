import { useDecideInvitation, useMyInvitations } from "@/api/queries";

/**
 * Invitations addressed to the signed-in person, across the top of every page. The
 * Next.js app's InviteBanner. Joining switches to that workspace; nothing shows if
 * the invitations cannot be loaded (the banner is not worth an error of its own).
 */
export function InviteBanner() {
  const mine = useMyInvitations();
  const decide = useDecideInvitation();
  const invites = mine.data?.invitations ?? [];
  if (!invites.length) return null;
  const busyId = decide.isPending ? decide.variables?.id : undefined;

  return (
    <div className="invite-bar" role="region" aria-label="Invitations for you">
      {invites.map((i) => (
        <div className="invite-row" key={i.id}>
          <div>
            <span className="eyebrow">Invitation</span>
            <div>
              <strong>{i.invited_by_name}</strong> invited you to <strong>{i.org_name}</strong> as {i.role}.
            </div>
          </div>
          <div className="row-actions" style={{ gap: 8 }}>
            <button className="btn" onClick={() => decide.mutate({ id: i.id, action: "decline" })} disabled={busyId === i.id}>
              Decline
            </button>
            <button
              className="btn btn-primary"
              onClick={() => decide.mutate({ id: i.id, action: "accept" })}
              disabled={busyId === i.id}
            >
              {busyId === i.id ? "Joining…" : "Join workspace"}
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
