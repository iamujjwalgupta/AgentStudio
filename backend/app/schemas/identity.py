"""What /api/me returns, and what sign-in accepts."""

from enum import StrEnum

from pydantic import BaseModel, Field


class Permission(StrEnum):
    """What the signed-in person may do in the workspace they are viewing.

    The owner and admins manage members, publish agents and create workspaces; the owner and
    approvers decide held actions, as in the Next.js app. The owner and admins manage the
    connections and apps everyone uses; the workspace's security settings can let builders too.
    """

    MANAGE_MEMBERS = "manage_members"
    PUBLISH_AGENTS = "publish_agents"
    CREATE_WORKSPACE = "create_workspace"
    DECIDE_APPROVALS = "decide_approvals"
    MANAGE_CONNECTIONS = "manage_connections"
    MANAGE_APPS = "manage_apps"


class Membership(BaseModel):
    org_id: str
    org_name: str
    role: str
    is_owner: bool
    blocked: str | None = Field(
        default=None, description="Why it cannot be opened now: suspended, or sso (its own sign-in is required)."
    )
    sso: str | None = Field(default=None, description="When that is sso: the name to start its sign-in with.")


class Me(BaseModel):
    id: str
    email: str
    name: str
    org_id: str = Field(description="The workspace being viewed; every workspace-scoped request uses it.")
    org_name: str
    role: str = Field(description="Role in the workspace being viewed: admin, builder or approver.")
    is_owner: bool
    timezone: str
    memberships: list[Membership]
    permissions: list[Permission]
    can_manage_members: bool
    can_publish: bool
    platform_admin: bool = Field(default=False, description="Runs the installation: the platform's own pages.")
    signed_in_with: str = Field(default="password", description="password, or sso (the workspace's own provider).")
    limited: bool = Field(
        default=False, description="Signed in through one workspace's provider: this session opens only that one."
    )


class LoginIn(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1000)


class Ok(BaseModel):
    ok: bool = True
