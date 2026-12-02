"""What /api/me returns, and what sign-in accepts."""

from enum import StrEnum

from pydantic import BaseModel, Field


class Permission(StrEnum):
    """What the signed-in person may do in the workspace they are viewing.

    The rules the Next.js app applies today: owner and admins manage members,
    publish agents and create workspaces; the owner and approvers decide held actions.
    """

    MANAGE_MEMBERS = "manage_members"
    PUBLISH_AGENTS = "publish_agents"
    CREATE_WORKSPACE = "create_workspace"
    DECIDE_APPROVALS = "decide_approvals"


class Membership(BaseModel):
    org_id: str
    org_name: str
    role: str
    is_owner: bool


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


class LoginIn(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1000)


class Ok(BaseModel):
    ok: bool = True
