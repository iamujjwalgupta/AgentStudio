"""Who may delete an agent: a port of src/lib/agent-perms.ts. Deleting takes every
version, run and approval with it.

- An admin (the workspace owner counts as one) may delete any agent.
- The person who created an agent may delete it while it has never been
  published: until then it is their own work in progress.
- Once published, it has been live for the workspace, so only an admin may.

The frontend applies the same rule (src/lib/agentPerms.ts) to what it offers; this
is the one that is enforced. Deleting also always asks for the password.
"""

from typing import Any


def can_delete_agent(user_id: str, can_publish: bool, agent: dict[str, Any]) -> bool:
    if can_publish:
        return True
    owner = agent.get("owner_id")
    return agent.get("published_ver") is None and bool(owner) and str(owner) == user_id


def delete_denied_reason(agent: dict[str, Any]) -> str:
    """Why someone may not delete, in words for the menu and the error."""
    if agent.get("published_ver") is not None:
        return "Only an admin can delete an agent that has been published. Retire it instead."
    return "Only the person who created this draft, or an admin, can delete it."
