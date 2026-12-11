from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from linkedin.enums import ProfileState


class Outcome(models.TextChoices):
    CONVERTED = "converted"
    NOT_INTERESTED = "not_interested"
    WRONG_FIT = "wrong_fit"
    NO_BUDGET = "no_budget"
    HAS_SOLUTION = "has_solution"
    BAD_TIMING = "bad_timing"
    UNRESPONSIVE = "unresponsive"
    UNKNOWN = "unknown"


class Deal(models.Model):
    class Meta:
        verbose_name = _("Deal")
        verbose_name_plural = _("Deals")
        constraints = [
            models.UniqueConstraint(fields=["lead", "campaign"], name="unique_deal_per_campaign"),
        ]

    lead = models.ForeignKey("Lead", on_delete=models.CASCADE)
    campaign = models.ForeignKey(
        "linkedin.Campaign", on_delete=models.CASCADE, related_name="deals",
    )
    state = models.CharField(
        max_length=20,
        choices=[(s.value, s.value) for s in ProfileState],
        default=ProfileState.QUALIFIED,
    )
    outcome = models.CharField(
        max_length=20,
        choices=Outcome.choices,
        blank=True,
        default="",
    )
    reason = models.TextField(blank=True, default="")
    connect_attempts = models.IntegerField(default=0)
    backoff_hours = models.IntegerField(default=0)
    unanswered_follow_up_count = models.IntegerField(
        default=0,
        help_text="Number of consecutive AI follow-ups without a reply"
    )
    send_retry_count = models.IntegerField(
        default=0,
        help_text="Consecutive failed message sends awaiting retry. Reset on a "
                  "successful send; used to back off then give up gracefully.",
    )
    next_check_pending_at = models.DateTimeField(null=True, blank=True, db_index=True)
    next_follow_up_at = models.DateTimeField(
        null=True, blank=True, db_index=True,
        help_text="When the next nudge/first-message is due (unified check_messages handler)",
    )
    profile_summary = models.JSONField(null=True, blank=True, default=None)
    chat_summary = models.JSONField(null=True, blank=True, default=None)
    agent_user_states = models.JSONField(
        null=True, blank=True, default=None,
        help_text="Last agent user states (RecipientState, ConversationState, RelationshipState, BeliefState)",
    )
    agent_objective_category = models.CharField(
        max_length=20, blank=True, default="",
        help_text="Last agent objective category",
    )
    agent_objective = models.TextField(
        blank=True, default="",
        help_text="Last agent objective description",
    )
    agent_action_reason = models.TextField(
        blank=True, default="",
        help_text="Last agent action reason",
    )
    agent_conversation_summary = models.TextField(
        blank=True, default="",
        help_text="Last agent conversation summary",
    )
    opportunity_assessment = models.JSONField(
        null=True, blank=True, default=None,
        help_text="Last opportunity detector assessment (OpportunityAssessment)",
    )
    opportunity_flagged = models.BooleanField(
        default=False,
        help_text="Set when the opportunity detector triggered a notification — "
                  "human takeover in progress, agent auto-replies are paused",
    )
    # ── Funnel / value accounting (see docs/money_as_illusion_matrix.md) ──
    value = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Monetary value of the closed deal — the price vector p.",
    )
    cost_to_deliver = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Cost to deliver the service for this deal (optional).",
    )
    is_referral = models.BooleanField(
        default=False,
        help_text="True when the lead arrived via referral from an existing "
                  "client — the growth knob g.",
    )
    creation_date = models.DateTimeField(default=timezone.now)
    update_date = models.DateTimeField(auto_now=True)

    def __str__(self):
        lead_str = str(self.lead) if self.lead_id else "?"
        return f"{lead_str} [{self.state}]"


class DealStateTransition(models.Model):
    """Append-only log of ``Deal`` state changes — the funnel transition matrix source.

    One row per state change, plus one row per Deal creation (``from_state=""``,
    the funnel entry). The ``pipeline_matrix`` management command aggregates these
    into conversion rates and the inverse funnel. See
    ``docs/money_as_illusion_matrix.md``.
    """

    class Meta:
        app_label = "crm"
        indexes = [
            models.Index(fields=["campaign", "created_at"]),
            models.Index(fields=["from_state", "to_state"]),
        ]

    deal = models.ForeignKey(
        Deal, on_delete=models.CASCADE, related_name="state_transitions",
    )
    campaign = models.ForeignKey(
        "linkedin.Campaign", on_delete=models.CASCADE, related_name="state_transitions",
    )
    from_state = models.CharField(max_length=20, blank=True, default="")
    to_state = models.CharField(max_length=20)
    reason = models.CharField(max_length=500, blank=True, default="")
    outcome = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    @classmethod
    def record(cls, deal, from_state, to_state, reason="", outcome=""):
        """Record a single state transition for ``deal`` (accepts enums or strings)."""
        from_state = getattr(from_state, "value", from_state) or ""
        to_state = getattr(to_state, "value", to_state)
        return cls.objects.create(
            deal=deal,
            campaign=deal.campaign,
            from_state=from_state,
            to_state=to_state,
            reason=(reason or "")[:500],
            outcome=getattr(outcome, "value", outcome) or "",
        )

    def __str__(self):
        return f"{self.from_state or '(entry)'} -> {self.to_state}"
