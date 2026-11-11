"""Whether the background queue runner may run.

The runner ships off. Turning it on is two deliberate steps, because a consumer that starts claiming
preserved queue entries during an installation can re-run or strand work: the request
(``queue_runner_enabled: true`` or ``ALIS_QUEUE_RUNNER_ENABLED=1``) and the acknowledgement that the
preserved queue state was reviewed (``queue_runner_ack: reviewed`` or ``ALIS_QUEUE_RUNNER_ACK=reviewed``).
A request without the acknowledgement is refused: the runner stays off, dispatch stays HTTP-owned, and the
refusal is visible on ``/health`` and as one ``ALERT`` line at startup. The redeploy script's verification
reads the same field, so a deployment whose runner state differs from what the deployment expects rolls
itself back.
"""
from __future__ import annotations

from typing import Mapping

ACK_VALUE = "reviewed"
ENFORCED_TEXT = ("requested but not acknowledged: the runner stays off until queue_runner_ack is "
                 f"{ACK_VALUE!r} (or ALIS_QUEUE_RUNNER_ACK={ACK_VALUE}) after the preserved queue state was reviewed")


def runner_policy(cfg: Mapping, env: Mapping[str, str]) -> dict:
    """requested, acknowledged, enabled (both), and the enforcement text when a request is refused."""
    requested = bool(cfg.get("queue_runner_enabled", False)) or env.get("ALIS_QUEUE_RUNNER_ENABLED") == "1"
    acknowledged = (str(cfg.get("queue_runner_ack") or "").strip() == ACK_VALUE
                    or env.get("ALIS_QUEUE_RUNNER_ACK") == ACK_VALUE)
    enabled = requested and acknowledged
    return {
        "requested": requested,
        "acknowledged": acknowledged,
        "enabled": enabled,
        "enforced": ENFORCED_TEXT if requested and not acknowledged else None,
    }
