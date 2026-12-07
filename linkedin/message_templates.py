# linkedin/message_templates.py
"""Per-campaign message templates for the fixed cold-outreach sequence.

Campaigns with a ``first_message_template`` use a deterministic two-touch
sequence instead of the AI outreach agent:

1. first message right after the connection is accepted
2. one follow-up three days later, then the deal is closed as unresponsive

Replies are still handled by the AI conversation agent.
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

TEMPLATE_SEQUENCE_MAX_MESSAGES = 2
TEMPLATE_SEQUENCE_DELAY_DAYS = 3

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_TRAILING_WHITESPACE_RE = re.compile(r"[ \t]+$", re.MULTILINE)


def _template_values(deal, campaign) -> dict[str, str]:
    """Values available to message templates, resolved per lead and campaign."""
    lead = deal.lead
    first_name = (lead.first_name or "").strip()
    return {
        "first_name": first_name or "there",
        "last_name": (lead.last_name or "").strip(),
        "industry": (lead.industry or "").strip(),
        "booking_link": (campaign.booking_link or "").strip(),
    }


def template_for_step(campaign, deal) -> str:
    """Return the campaign template for the deal's current sequence step.

    Step 0 is the first message, step 1 is the single follow-up. Later steps
    have no template (the handler closes the deal instead of sending).
    """
    if deal.unanswered_follow_up_count == 0:
        return campaign.first_message_template or ""
    if deal.unanswered_follow_up_count == 1:
        return campaign.follow_up_template or ""
    return ""


def render_message_template(template: str, deal, campaign) -> str:
    """Render ``{placeholder}`` tokens in *template* for this deal.

    Unknown placeholders are logged and left visible so the admin can spot
    typos instead of silently sending a malformed message.
    """
    values = _template_values(deal, campaign)

    def _replace(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            logger.warning("Unknown message-template placeholder {%s}", key)
            return match.group(0)
        return values[key]

    rendered = _PLACEHOLDER_RE.sub(_replace, template)
    return _TRAILING_WHITESPACE_RE.sub("", rendered).strip()
