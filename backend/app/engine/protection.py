"""What protects a run, decided when it starts and kept with it (runs.spec, "protection"), so
both runtimes, team runs and the public API all apply the same thing, and a run does not change
its rules halfway through. A run started before a rule existed carries on without it.

    marks   text from outside is marked as data (settings.mark_untrusted_output)
    urls    "given": after reading text that tries to instruct the agent, the run opens only web
            addresses it was given; "any": it does not (the workspace's choice)
    mask    what is masked in every run, over whatever the agent's own settings ask
            (app/security/masking.py)
"""

from typing import Any

from app.domain.security_policy import masking_of, urls_of
from app.engine.context import Deps
from app.repositories.security_policy import policy_of


async def protected(deps: Deps, org_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    """The spec a run is started with. Whatever the spec itself says under "protection" is not
    believed: only the server and the workspace's admins decide it."""
    async with deps.session() as s:
        policy = await policy_of(s, org_id)
    return {
        **spec,
        "protection": {
            "marks": deps.settings.mark_untrusted_output,
            "urls": urls_of(policy),
            "mask": [k for k, on in masking_of(policy).items() if on],
        },
    }
