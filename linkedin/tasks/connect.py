# linkedin/tasks/connect.py
"""Connect task — resolves one candidate from the campaign pool and acts.

Lazy: the task payload carries only ``campaign_id``. The handler picks
its candidate at execution time via the campaign's ``ConnectStrategy``.
No self-rescheduling — pacing is owned by ``tasks/scheduler.py``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from termcolor import colored

from linkedin.db.deals import increment_connect_attempts, set_profile_state
from linkedin.db.leads import disqualify_lead
from linkedin.enums import ProfileState
from linkedin.exceptions import (
    ProfileInaccessibleError,
    ReachedConnectionLimit,
    SkipProfile,
)
from linkedin.models import ActionLog
from linkedin.notification import FailureEvent, notify_failure

logger = logging.getLogger(__name__)

MAX_CONNECT_ATTEMPTS = 3


@dataclass
class ConnectStrategy:
    find_candidate: Callable
    pre_connect: Callable | None
    qualifier: object


def strategy_for(campaign, qualifiers):
    """Build the right ConnectStrategy based on campaign type."""
    qualifier = qualifiers.get(campaign.pk)

    from linkedin.pipeline.pools import find_candidate

    qualifier = qualifiers.get(campaign.pk)

    return ConnectStrategy(
        find_candidate=lambda s: find_candidate(s, qualifier),
        pre_connect=None,
        qualifier=qualifier,
    )


def handle_connect(task, session, qualifiers):
    from linkedin.actions.connect import send_connection_request
    from linkedin.actions.status import get_connection_status

    campaign = session.campaign
    strategy = strategy_for(campaign, qualifiers)

    if not session.linkedin_profile.can_execute(ActionLog.ActionType.CONNECT):
        logger.info("[%s] connect: daily limit reached — slot skipped", campaign)
        return

    candidate = strategy.find_candidate(session)
    if candidate is None:
        logger.info("[%s] connect: no candidate available — slot skipped", campaign)
        return

    public_id = candidate["public_identifier"]
    profile = candidate.get("profile") or candidate

    from crm.models import Deal

    deal = Deal.objects.filter(
        lead__public_identifier=public_id,
        campaign=session.campaign,
    ).first()
    reason = deal.reason if deal else ""
    stats = strategy.qualifier.explain(candidate, session) if strategy.qualifier else ""
    logger.info("[%s] %s", campaign, colored("▶ connect", "cyan", attrs=["bold"]))
    logger.info("[%s] %s (%s) — %s", campaign, public_id, stats, reason or "")

    try:
        status = get_connection_status(session, profile)

        if status in (ProfileState.CONNECTED, ProfileState.PENDING):
            # set_profile_state fires on_deal_state_entered, which stamps
            # next_check_pending_at on PENDING and no-ops on CONNECTED.
            set_profile_state(session, public_id, status.value)
            return

        # get_connection_status already navigated to the profile page
        new_state = send_connection_request(session=session, profile=profile)

        if new_state == ProfileState.QUALIFIED:
            # No Connect button found — track attempt, disqualify after MAX_CONNECT_ATTEMPTS
            attempts = increment_connect_attempts(session, public_id)
            if attempts >= MAX_CONNECT_ATTEMPTS:
                reason = f"Unreachable: no Connect button after {attempts} attempts"
                disqualify_lead(public_id)
                set_profile_state(
                    session, public_id, ProfileState.FAILED.value, reason=reason
                )
                logger.warning("Disqualified %s — %s", public_id, reason)
                notify_failure(FailureEvent(
                    title="Lead Disqualified — No Connect Button",
                    detail=f"{public_id}: no Connect button after {attempts} attempts",
                    campaign=str(session.campaign),
                    task_type="connect",
                    lead=public_id,
                ))
            else:
                set_profile_state(session, public_id, new_state.value)
                logger.debug(
                    "%s: connect attempt %d/%d — no button found",
                    public_id,
                    attempts,
                    MAX_CONNECT_ATTEMPTS,
                )
        else:
            set_profile_state(session, public_id, new_state.value)
            session.linkedin_profile.record_action(
                ActionLog.ActionType.CONNECT,
                session.campaign,
            )

    except ReachedConnectionLimit as e:
        logger.warning("Rate limited: %s", e)
        # LinkedIn's invitation cap is weekly (can persist up to a month), so
        # store a persistent restriction instead of just exhausting "today".
        session.linkedin_profile.mark_exhausted(ActionLog.ActionType.CONNECT, days=7)
        notify_failure(FailureEvent(
            title="LinkedIn Connection Limit Reached",
            detail=str(e),
            campaign=str(session.campaign),
            task_type="connect",
        ))
    except ProfileInaccessibleError as e:
        logger.warning("Profile inaccessible — marking FAILED: %s", e)
        set_profile_state(
            session,
            public_id,
            ProfileState.FAILED.value,
            reason=f"Profile inaccessible: {e}",
        )
        notify_failure(FailureEvent(
            title="Profile Inaccessible",
            detail=f"{public_id}: {e}",
            campaign=str(session.campaign),
            task_type="connect",
            lead=public_id,
        ))
    except SkipProfile as e:
        logger.warning("Skipping %s: %s", public_id, e)
        set_profile_state(session, public_id, ProfileState.FAILED.value)
