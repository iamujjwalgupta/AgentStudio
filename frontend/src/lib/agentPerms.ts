/**
 * Who may delete an agent, for what the page offers: the same rule the API enforces
 * (backend app/domain/agent_perms.py, from the Next.js app's lib/agent-perms.ts).
 *
 * - An admin (the workspace owner counts as one) may delete any agent.
 * - Its creator may delete it while it has never been published.
 * - Once published, only an admin may. Deleting always asks for the password too.
 */

type Actor = { id: string; can_publish: boolean };
type Target = { owner_id: string | null; published_ver: number | null };

export function canDeleteAgent(u: Actor, a: Target): boolean {
  if (u.can_publish) return true;
  return a.published_ver == null && !!a.owner_id && a.owner_id === u.id;
}

/** Why someone may not delete, in words for the menu. */
export function deleteDeniedReason(a: Target): string {
  if (a.published_ver != null) return "Only an admin can delete an agent that has been published. Retire it instead.";
  return "Only the person who created this draft, or an admin, can delete it.";
}
