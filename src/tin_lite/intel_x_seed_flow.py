"""The `intel.x_list_seed` workflow's body, kept free of I/O imports for Temporal's sandbox.
The steps it calls and why it paces them are in intel_x_seed."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

WORKFLOW_NAME = "intel.x_list_seed"
# A client's List holds fewer than 120 accounts.
MAX_ACCOUNTS = 119
# Seconds between two member adds: slow enough to look like a person working through a list.
GAP_SECONDS = (15.0, 35.0)
# Each step writes to X at most once and records it; Temporal never resends one.
ONCE = RetryPolicy(maximum_attempts=1)


async def run_seed(seed_id: str) -> None:
    """Create the List when needed, then add each account, far apart; stop when a step says
    the seeding is done or stopped."""
    created = await workflow.execute_activity(
        "intel_x_seed_create",
        seed_id,
        start_to_close_timeout=timedelta(minutes=2),
        retry_policy=ONCE,
    )
    if created["status"] != "adding":
        return
    low, high = GAP_SECONDS
    for _ in range(MAX_ACCOUNTS + 1):
        added = await workflow.execute_activity(
            "intel_x_seed_add",
            seed_id,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=ONCE,
        )
        if added["status"] != "adding":
            return
        await workflow.sleep(timedelta(seconds=low + workflow.random().random() * (high - low)))
