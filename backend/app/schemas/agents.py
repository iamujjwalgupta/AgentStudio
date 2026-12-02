"""The Agents list response: the same JSON the Next.js app's /api/agents/list returns."""

from datetime import datetime

from pydantic import BaseModel


class AgentRow(BaseModel):
    id: str
    name: str
    description: str
    archetype: str
    status: str
    published_ver: int | None
    run_count: int
    domain: str | None
    industry: str | None
    process: str | None
    process_name: str | None
    next_run_at: datetime | None
    schedule_caveat: str
    last_run_at: datetime | None
    last_run_status: str | None
    pending_approvals: int
    owner_id: str | None


class AgentListSummary(BaseModel):
    live: int
    drafts: int
    scheduled: int
    ranThisWeek: int
    awaiting: int
    retired: int


class IndustryFacet(BaseModel):
    name: str
    count: int


class ProcessFacet(BaseModel):
    code: str
    count: int
    live: int
    functions: list[str]
    industries: list[str]


class AgentListFacets(BaseModel):
    types: dict[str, int]
    industries: list[IndustryFacet]
    processes: list[ProcessFacet]
    otherProcess: int


class AgentListPage(BaseModel):
    agents: list[AgentRow]
    total: int
    totalAll: int
    retiredCount: int
    page: int
    pageSize: int
    summary: AgentListSummary | None = None
    facets: AgentListFacets | None = None
