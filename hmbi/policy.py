"""Instance policy: the household decisions that bind every user, declared to HMC.

Until 2.04.0 these were an Administration page's switches, stored as one `instance_policy` row.
They are household settings, so they are declared in the hm-app document (contract 2.0
`settings`, hmbi/main.py INSTANCE_SETTINGS) and set in HMC (HMC
managed-only-plan phase 4b: the app's own Settings holds only what a person sets for themselves).
This module reads them from HMC's copy (hmbi/runtime.py); the Administration page shows them
read-only. A value HMC does not hold yet (before its first copy) is the default, which is the
direction where nothing leaves the house and no foreign code runs.

- `hosted_llm_allowed`: whether any hosted model (OpenAI, Anthropic, Gemini)
  may see a family document at all. Off by default. The operator's answer was
  "with explicit setting in Administration", so a stored key is not consent:
  the key can be there and the switch still off.
- `source_dropins_allowed`: whether code from data/sources may be imported
  and synced. Off by default; descriptor-only inventory needs no consent.
- `folder_owner`: the HMC handle of whoever owns a file dropped in the root of the watched
  folder. A file in a subfolder named after a user goes to that user; a root file with no owner
  set is left where it is. Up to 0.3.0 such files went to a hidden "Folder Watch" account nobody
  could sign in as, so its proposals would have been invisible.
"""
from typing import Any

# The declared keys and what each is before HMC holds a value.
DEFAULTS: dict[str, Any] = {
    "hosted_llm_allowed": False,
    "source_dropins_allowed": False,
    "folder_owner": None,
}
# What `folder_owner` holds when nobody is chosen: an enum has no empty choice, and the document
# may be read before HMC has listed anyone (hmbi/main.py `instance_settings`).
NOBODY = "none"
POLICY_KEY = "instance_policy"  # the old row (hand_over reads it once, then deletes it)


def get(name: str) -> Any:
    import hmbi.runtime as runtime
    v = runtime.value(name)
    if name == "folder_owner":
        return v if isinstance(v, str) and v and v != NOBODY else None
    return v if isinstance(v, bool) else DEFAULTS.get(name)


def snapshot() -> dict[str, Any]:
    return {k: get(k) for k in DEFAULTS}


async def folder_owner_id(session) -> int | None:
    """The `users.id` of the folder owner, or None. HMC names a person by handle, which hmbi
    keeps as `hmc_sub` (hmbi/auth.py); a handle with no row yet (nobody has opened hmbi and the
    people copy has not reached it) is nobody, and the file stays where it is."""
    from sqlalchemy import func, select
    from hmbi.models import User
    handle = get("folder_owner")
    if not handle:
        return None
    return (await session.execute(select(User.id).where(
        func.lower(User.hmc_sub) == handle.lower()))).scalar_one_or_none()
