# tests/tasks/test_tasks.py
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from crm.models import Deal
from linkedin.agents.follow_up import FollowUpDecision, ConversationStateSnapshot, RecipientState, ConversationState, RelationshipState, BeliefState, Objective
from linkedin.db.deals import set_profile_state
from linkedin.db.leads import create_enriched_lead, promote_lead_to_deal
from linkedin.enums import ProfileState
from linkedin.exceptions import ReachedConnectionLimit, SkipProfile
from linkedin.ml.qualifier import BayesianQualifier
from linkedin.models import ActionLog, Task
from linkedin.tasks.check_pending import handle_check_pending
from linkedin.tasks.connect import ConnectStrategy, handle_connect
from linkedin.tasks.check_messages import (
    MAX_SEND_RETRIES,
    SEND_RETRY_BACKOFF_HOURS,
    _handle_follow_up_nudge,
)

SAMPLE_PROFILE = {
    "first_name": "Alice",
    "last_name": "Smith",
    "headline": "Engineer",
    "positions": [{"company_name": "Acme"}],
}


def _mock_strategy(candidate, qualifier=None):
    """Build a ConnectStrategy that returns a fixed candidate."""
    return ConnectStrategy(
        find_candidate=lambda s: candidate,
        pre_connect=None,
        qualifier=qualifier or MagicMock(explain=lambda *a, **kw: ""),
    )


def _assert_deal_state(session, public_id, expected_state: ProfileState):
    from crm.models import Deal

    deal = Deal.objects.get(
        lead__linkedin_url=f"https://www.linkedin.com/in/{public_id}/",
        campaign=session.campaign,
    )
    assert deal.state == expected_state


def _make_qualified(session, public_id="alice"):
    url = f"https://www.linkedin.com/in/{public_id}/"
    create_enriched_lead(session, url, SAMPLE_PROFILE)
    promote_lead_to_deal(session, public_id)


def _make_pending_due(session, public_id="alice"):
    """Create a PENDING deal whose ``next_check_pending_at`` is overdue."""
    _make_qualified(session, public_id)
    set_profile_state(session, public_id, ProfileState.PENDING.value)
    from crm.models import Deal
    Deal.objects.filter(lead__public_identifier=public_id).update(
        next_check_pending_at=timezone.now() - timedelta(minutes=1),
    )
    Task.objects.all().delete()


def _make_connected(session, public_id="alice"):
    _make_qualified(session, public_id)
    set_profile_state(session, public_id, ProfileState.CONNECTED.value)
    Task.objects.all().delete()


def _make_task(task_type, payload, **kwargs):
    """Create a lazy task and mark it RUNNING (matching daemon behavior)."""
    return Task.objects.create(
        task_type=task_type,
        status=Task.Status.RUNNING,
        scheduled_at=kwargs.pop("scheduled_at", timezone.now()),
        started_at=timezone.now(),
        payload=payload,
        **kwargs,
    )


def _build_context(fake_session):
    """Build qualifiers dict for task handlers."""
    qualifier = BayesianQualifier(seed=42)
    qualifier.rank_profiles = lambda profiles, **kw: profiles
    return {fake_session.campaign.pk: qualifier}


# ── handle_connect tests ────────────────────────────────────────


@pytest.mark.django_db
class TestHandleConnect:
    @pytest.fixture(autouse=True)
    def _db(self, db):
        pass

    def _candidate(self):
        return {
            "public_identifier": "alice",
            "url": "https://www.linkedin.com/in/alice/",
            "profile": SAMPLE_PROFILE,
        }

    @patch("linkedin.tasks.connect.strategy_for")
    @patch("linkedin.actions.search.visit_profile")
    @patch("linkedin.actions.connect.send_connection_request")
    @patch("linkedin.actions.status.get_connection_status")
    def test_sends_connection_and_records(
        self, mock_status, mock_send, mock_visit, mock_strategy, fake_session
    ):
        _make_qualified(fake_session)
        mock_strategy.return_value = _mock_strategy(self._candidate())
        mock_status.return_value = ProfileState.QUALIFIED
        mock_send.return_value = ProfileState.PENDING

        task = _make_task(Task.TaskType.CONNECT, {"campaign_id": fake_session.campaign.pk})
        handle_connect(task, fake_session, _build_context(fake_session))

        _assert_deal_state(fake_session, "alice", ProfileState.PENDING)
        assert (
            ActionLog.objects.filter(action_type=ActionLog.ActionType.CONNECT).count()
            == 1
        )

    @patch("linkedin.tasks.connect.strategy_for")
    @patch("linkedin.actions.search.visit_profile")
    @patch("linkedin.actions.connect.send_connection_request")
    @patch("linkedin.actions.status.get_connection_status")
    def test_pending_stamps_next_check(self, mock_status, mock_send, mock_visit, mock_strategy, fake_session):
        """Connect → PENDING: state hook should stamp next_check_pending_at, no follow-up Task."""
        _make_qualified(fake_session)
        mock_strategy.return_value = _mock_strategy(self._candidate())
        mock_status.return_value = ProfileState.QUALIFIED
        mock_send.return_value = ProfileState.PENDING

        task = _make_task(Task.TaskType.CONNECT, {"campaign_id": fake_session.campaign.pk})
        handle_connect(task, fake_session, _build_context(fake_session))

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        assert deal.next_check_pending_at is not None
        assert not Task.objects.filter(task_type=Task.TaskType.CHECK_PENDING).exists()

    @patch("linkedin.tasks.connect.strategy_for")
    @patch("linkedin.actions.status.get_connection_status")
    def test_marks_preexisting_connected(
        self, mock_status, mock_strategy, fake_session
    ):
        _make_qualified(fake_session)
        mock_strategy.return_value = _mock_strategy(self._candidate())
        mock_status.return_value = ProfileState.CONNECTED

        task = _make_task(Task.TaskType.CONNECT, {"campaign_id": fake_session.campaign.pk})
        handle_connect(task, fake_session, _build_context(fake_session))

        _assert_deal_state(fake_session, "alice", ProfileState.CONNECTED)
        # Lazy model: no follow_up Task is created on CONNECTED state entry.
        assert not Task.objects.filter(task_type=Task.TaskType.FOLLOW_UP).exists()

    @patch("linkedin.tasks.connect.strategy_for")
    @patch("linkedin.actions.status.get_connection_status")
    def test_handles_rate_limit(self, mock_status, mock_strategy, fake_session):
        _make_qualified(fake_session)
        mock_strategy.return_value = _mock_strategy(self._candidate())
        mock_status.side_effect = ReachedConnectionLimit("weekly limit")

        task = _make_task(Task.TaskType.CONNECT, {"campaign_id": fake_session.campaign.pk})
        handle_connect(task, fake_session, _build_context(fake_session))

        assert ActionLog.ActionType.CONNECT in fake_session.linkedin_profile._exhausted

    @patch("linkedin.tasks.connect.strategy_for")
    @patch("linkedin.actions.search.visit_profile")
    @patch("linkedin.actions.connect.send_connection_request")
    @patch("linkedin.actions.status.get_connection_status")
    def test_handles_skip_profile(
        self, mock_status, mock_send, mock_visit, mock_strategy, fake_session
    ):
        _make_qualified(fake_session)
        mock_strategy.return_value = _mock_strategy(self._candidate())
        mock_status.return_value = ProfileState.QUALIFIED
        mock_send.side_effect = SkipProfile("bad profile")

        task = _make_task(Task.TaskType.CONNECT, {"campaign_id": fake_session.campaign.pk})
        handle_connect(task, fake_session, _build_context(fake_session))

        _assert_deal_state(fake_session, "alice", ProfileState.FAILED)

    @patch("linkedin.tasks.connect.strategy_for")
    def test_skips_when_no_candidate(self, mock_strategy, fake_session):
        """Lazy: handler marks the slot done; planner re-plans next window."""
        mock_strategy.return_value = _mock_strategy(None)

        task = _make_task(Task.TaskType.CONNECT, {"campaign_id": fake_session.campaign.pk})
        handle_connect(task, fake_session, _build_context(fake_session))

        # No new tasks created by the handler.
        assert Task.objects.exclude(pk=task.pk).count() == 0

    def test_skips_when_rate_limited(self, fake_session):
        fake_session.linkedin_profile.connect_daily_limit = 0
        fake_session.linkedin_profile.save(update_fields=["connect_daily_limit"])

        task = _make_task(Task.TaskType.CONNECT, {"campaign_id": fake_session.campaign.pk})
        handle_connect(task, fake_session, _build_context(fake_session))

        assert Task.objects.exclude(pk=task.pk).count() == 0


# ── handle_check_pending tests ──────────────────────────────────────


@pytest.mark.django_db
class TestHandleCheckPending:
    @pytest.fixture(autouse=True)
    def _db(self, db):
        pass

    @patch("linkedin.actions.status.get_connection_status")
    def test_transitions_due_deal_to_connected(self, mock_status, fake_session):
        mock_status.return_value = ProfileState.CONNECTED
        _make_pending_due(fake_session)

        task = _make_task(Task.TaskType.CHECK_PENDING, {"campaign_id": fake_session.campaign.pk})
        handle_check_pending(task, fake_session, _build_context(fake_session))

        _assert_deal_state(fake_session, "alice", ProfileState.CONNECTED)
        # Lazy model: no follow_up task is auto-enqueued on the transition.
        assert not Task.objects.filter(task_type=Task.TaskType.FOLLOW_UP).exists()

    @patch("linkedin.actions.status.get_connection_status")
    def test_stays_pending_doubles_backoff_and_restamps(self, mock_status, fake_session):
        mock_status.return_value = ProfileState.PENDING
        _make_pending_due(fake_session)
        from linkedin.url_utils import public_id_to_url
        Deal.objects.filter(lead__linkedin_url=public_id_to_url("alice")).update(backoff_hours=72)

        before = timezone.now()
        task = _make_task(Task.TaskType.CHECK_PENDING, {"campaign_id": fake_session.campaign.pk})
        handle_check_pending(task, fake_session, _build_context(fake_session))

        deal = Deal.objects.get(lead__linkedin_url=public_id_to_url("alice"))
        assert deal.backoff_hours == 144  # 72 × 2
        # next_check_pending_at re-stamped by the state hook to now + 144h
        expected = before + timedelta(hours=144)
        assert abs((deal.next_check_pending_at - expected).total_seconds()) < 10

    def test_skips_when_no_due_deals(self, fake_session):
        # No PENDING deals at all → handler marks slot done.
        task = _make_task(Task.TaskType.CHECK_PENDING, {"campaign_id": fake_session.campaign.pk})
        handle_check_pending(task, fake_session, _build_context(fake_session))
        # No exceptions; no new tasks created.
        assert Task.objects.exclude(pk=task.pk).count() == 0

    @patch("linkedin.actions.status.get_connection_status")
    def test_ignores_not_yet_due_pending(self, mock_status, fake_session):
        """A PENDING deal whose next_check is in the future should not be picked."""
        _make_qualified(fake_session, "alice")
        set_profile_state(fake_session, "alice", ProfileState.PENDING.value)
        Deal.objects.filter(lead__public_identifier="alice").update(
            next_check_pending_at=timezone.now() + timedelta(hours=10),
        )
        Task.objects.all().delete()

        task = _make_task(Task.TaskType.CHECK_PENDING, {"campaign_id": fake_session.campaign.pk})
        handle_check_pending(task, fake_session, _build_context(fake_session))
        mock_status.assert_not_called()


# ── handle_follow_up tests ─────────────────────────────────────


@pytest.mark.django_db
def _sample_user_states(**overrides):
    """Build a default ConversationStateSnapshot for tests."""
    defaults = dict(
        recipient=RecipientState(recognition=3, authenticity=3, relevance=3, cognitive_effort=3, conversation_willingness=3),
        conversation=ConversationState(topic="test", momentum="stable", engagement=3),
        relationship=RelationshipState(familiarity=2, comfort=2, trust=2),
        belief=BeliefState(about_self="", about_them="", about_our_connection="", shared_interests="", about_me=""),
    )
    defaults.update(overrides)
    return ConversationStateSnapshot(**defaults)


_SAMPLE_USER_STATES = _sample_user_states()


class TestHandleFollowUp:
    """Tests for the nudge logic now in ``_handle_follow_up_nudge``."""

    @patch("linkedin.db.summaries.materialize_profile_summary_if_missing")
    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=True)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_send_message_records_action(self, mock_agent, mock_send, mock_sync, mock_materialize, fake_session):
        mock_agent.return_value = FollowUpDecision(
            action="send_message",
            message="Hello Alice!",
            follow_up_hours=72,
            user_states=_SAMPLE_USER_STATES,
            objective=Objective(category="acknowledge", description="Build initial rapport"),
            conversation_summary="First touch point",
            action_reason="Lead seems open to conversation",
        )
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        _handle_follow_up_nudge(fake_session, deal)

        mock_materialize.assert_called_once()
        materialized_deal = mock_materialize.call_args[0][0]
        assert materialized_deal.lead.public_identifier == "alice"

        mock_agent.assert_called_once()
        agent_deal = mock_agent.call_args[0][1]
        assert agent_deal.lead.public_identifier == "alice"

        mock_send.assert_called_once()
        mock_sync.assert_called_with(fake_session, "alice")
        assert ActionLog.objects.filter(action_type=ActionLog.ActionType.FOLLOW_UP).count() == 1

    @patch("linkedin.db.summaries.materialize_profile_summary_if_missing")
    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=False)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_send_failure_backs_off_and_keeps_connected(self, mock_agent, mock_send, mock_sync, mock_materialize, fake_session):
        mock_agent.return_value = FollowUpDecision(
            action="send_message",
            message="Hi!",
            follow_up_hours=24,
            user_states=_SAMPLE_USER_STATES,
            objective=Objective(category="continue", description="Explore interest"),
            conversation_summary="Quick check-in",
            action_reason="Quick check-in",
        )
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        _handle_follow_up_nudge(fake_session, deal)

        # A transient send failure must NOT demote an already-connected lead.
        assert (
            ActionLog.objects.filter(action_type=ActionLog.ActionType.FOLLOW_UP).count()
            == 0
        )
        deal = Deal.objects.get(
            lead__public_identifier="alice", campaign=fake_session.campaign
        )
        assert deal.state == ProfileState.CONNECTED
        assert deal.send_retry_count == 1
        assert deal.unanswered_follow_up_count == 0
        delay = deal.next_follow_up_at - timezone.now()
        assert timedelta(hours=SEND_RETRY_BACKOFF_HOURS) - timedelta(minutes=5) < delay <= timedelta(hours=SEND_RETRY_BACKOFF_HOURS, minutes=1)

    @patch("linkedin.db.summaries.materialize_profile_summary_if_missing")
    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=False)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_send_failure_gives_up_after_max_retries(self, mock_agent, mock_send, mock_sync, mock_materialize, fake_session):
        mock_agent.return_value = FollowUpDecision(
            action="send_message",
            message="Hi!",
            follow_up_hours=24,
            user_states=_SAMPLE_USER_STATES,
            objective=Objective(category="continue", description="Explore interest"),
            conversation_summary="Quick check-in",
            action_reason="Quick check-in",
        )
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        deal.send_retry_count = MAX_SEND_RETRIES - 1
        deal.save(update_fields=["send_retry_count"])

        _handle_follow_up_nudge(fake_session, deal)

        deal = Deal.objects.get(
            lead__public_identifier="alice", campaign=fake_session.campaign
        )
        assert deal.state == ProfileState.QUALIFIED
        assert deal.send_retry_count == MAX_SEND_RETRIES

    @patch("linkedin.db.summaries.materialize_profile_summary_if_missing")
    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_mark_completed_sets_state(
        self, mock_agent, mock_sync, mock_materialize, fake_session
    ):
        mock_agent.return_value = FollowUpDecision(
            action="mark_completed",
            outcome="unresponsive",
            follow_up_hours=0,
            user_states=_SAMPLE_USER_STATES,
            objective=Objective(category="wrap_up", description="Close deal"),
            conversation_summary="Lead stopped responding",
            action_reason="Lead not responding",
        )
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        _handle_follow_up_nudge(fake_session, deal)

        assert (
            ActionLog.objects.filter(action_type=ActionLog.ActionType.FOLLOW_UP).count()
            == 0
        )
        deal = Deal.objects.get(
            lead__public_identifier="alice", campaign=fake_session.campaign
        )
        assert deal.state == ProfileState.COMPLETED
        assert deal.outcome == "unresponsive"

    @patch("linkedin.db.summaries.materialize_profile_summary_if_missing")
    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_agent_decision_fields_are_saved(self, mock_agent, mock_sync, mock_materialize, fake_session):
        mock_agent.return_value = FollowUpDecision(
            action="wait",
            follow_up_hours=48,
            user_states=_SAMPLE_USER_STATES,
            objective=Objective(category="understand", description="Wait and observe"),
            conversation_summary="Lead is evaluating",
            action_reason="Lead needs more time",
        )
        _make_connected(fake_session)
        deal_before = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        original_update = deal_before.update_date

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        _handle_follow_up_nudge(fake_session, deal)

        deal_after = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        assert deal_after.update_date > original_update
        # Verify new agent decision fields are persisted
        assert deal_after.agent_user_states is not None
        assert deal_after.agent_objective_category == "understand"
        assert deal_after.agent_objective == "Wait and observe"
        assert deal_after.agent_action_reason == "Lead needs more time"
        assert deal_after.agent_conversation_summary == "Lead is evaluating"
        assert deal_after.agent_user_states["recipient"]["recognition"] == 3


def _configure_templates(fake_session):
    fake_session.campaign.booking_link = "https://cal.com/test"
    fake_session.campaign.first_message_template = (
        "Hi {first_name}, first touch. Book: {booking_link}"
    )
    fake_session.campaign.follow_up_template = (
        "Hi {first_name}, quick follow-up. Book: {booking_link}"
    )
    fake_session.campaign.save(update_fields=[
        "booking_link", "first_message_template", "follow_up_template",
    ])


class TestTemplateSequence:
    """The deterministic 2-touch sequence for campaigns with templates."""

    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=True)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_first_message_uses_template(
        self, mock_agent, mock_send, mock_sync, fake_session
    ):
        _configure_templates(fake_session)
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        _handle_follow_up_nudge(fake_session, deal)

        mock_agent.assert_not_called()
        mock_send.assert_called_once()
        assert mock_send.call_args[0][2] == (
            "Hi Alice, first touch. Book: https://cal.com/test"
        )
        assert ActionLog.objects.filter(action_type=ActionLog.ActionType.FOLLOW_UP).count() == 1

        deal.refresh_from_db()
        assert deal.state == ProfileState.CONNECTED
        assert deal.unanswered_follow_up_count == 1
        assert timedelta(hours=71) < (deal.next_follow_up_at - timezone.now()) <= timedelta(hours=73)

    @patch("linkedin.tasks.check_messages._has_manual_messages_recently", return_value=False)
    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=False)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_template_send_failure_keeps_connected_and_retries(
        self, mock_agent, mock_send, mock_sync, mock_manual, fake_session
    ):
        """A failed first-message send must not demote a connected lead."""
        _configure_templates(fake_session)
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        _handle_follow_up_nudge(fake_session, deal)

        mock_agent.assert_not_called()
        assert ActionLog.objects.filter(action_type=ActionLog.ActionType.FOLLOW_UP).count() == 0

        deal.refresh_from_db()
        assert deal.state == ProfileState.CONNECTED
        assert deal.send_retry_count == 1
        assert deal.unanswered_follow_up_count == 0
        delay = deal.next_follow_up_at - timezone.now()
        assert timedelta(hours=SEND_RETRY_BACKOFF_HOURS) - timedelta(minutes=5) < delay <= timedelta(hours=SEND_RETRY_BACKOFF_HOURS, minutes=1)

    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=True)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_follow_up_closes_immediately(
        self, mock_agent, mock_send, mock_sync, fake_session
    ):
        _configure_templates(fake_session)
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        deal.unanswered_follow_up_count = 1
        deal.save(update_fields=["unanswered_follow_up_count"])

        _handle_follow_up_nudge(fake_session, deal)

        mock_agent.assert_not_called()
        assert mock_send.call_args[0][2] == (
            "Hi Alice, quick follow-up. Book: https://cal.com/test"
        )

        deal.refresh_from_db()
        assert deal.state == ProfileState.COMPLETED
        assert deal.outcome == "unresponsive"
        assert deal.unanswered_follow_up_count == 2

    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=True)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_no_third_message(
        self, mock_agent, mock_send, mock_sync, fake_session
    ):
        _configure_templates(fake_session)
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        deal.unanswered_follow_up_count = 2
        deal.save(update_fields=["unanswered_follow_up_count"])

        _handle_follow_up_nudge(fake_session, deal)

        mock_send.assert_not_called()
        mock_agent.assert_not_called()
        deal.refresh_from_db()
        assert deal.state == ProfileState.COMPLETED
        assert deal.outcome == "unresponsive"

    @patch("linkedin.tasks.check_messages._has_manual_messages_recently", return_value=True)
    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=True)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_manual_message_pauses_sequence(
        self, mock_agent, mock_send, mock_sync, mock_manual, fake_session
    ):
        _configure_templates(fake_session)
        _make_connected(fake_session)

        deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
        _handle_follow_up_nudge(fake_session, deal)

        mock_send.assert_not_called()
        mock_agent.assert_not_called()
        deal.refresh_from_db()
        assert deal.state == ProfileState.CONNECTED
        assert deal.unanswered_follow_up_count == 0
        assert timedelta(days=6) < (deal.next_follow_up_at - timezone.now()) <= timedelta(days=8)

    @patch("linkedin.db.chat.sync_conversation")
    @patch("linkedin.actions.message.send_raw_message", return_value=True)
    @patch("linkedin.agents.follow_up.run_follow_up_agent")
    def test_blank_templates_fall_back_to_agent(
        self, mock_agent, mock_send, mock_sync, fake_session
    ):
        mock_agent.return_value = FollowUpDecision(
            action="send_message",
            message="Agent wrote this.",
            follow_up_hours=72,
            user_states=_SAMPLE_USER_STATES,
            objective=Objective(category="acknowledge", description="Rapport"),
            conversation_summary="First touch",
            action_reason="Open to chat",
        )
        with patch("linkedin.db.summaries.materialize_profile_summary_if_missing"):
            _make_connected(fake_session)
            deal = Deal.objects.get(lead__public_identifier="alice", campaign=fake_session.campaign)
            _handle_follow_up_nudge(fake_session, deal)

        mock_agent.assert_called_once()
        assert mock_send.call_args[0][2] == "Agent wrote this."


@pytest.mark.django_db
class TestTrackedDeals:
    def test_includes_recently_closed_unresponsive(self, fake_session):
        from crm.models import Lead
        from linkedin.tasks.check_messages import _tracked_deals

        _make_connected(fake_session)
        Lead.objects.filter(public_identifier="alice").update(
            urn="urn:li:fsd_profile:ALICE",
        )
        set_profile_state(
            fake_session, "alice",
            ProfileState.COMPLETED.value, outcome="unresponsive",
        )

        tracked = _tracked_deals(fake_session.campaign)
        assert any(d.lead.public_identifier == "alice" for d in tracked)

    def test_excludes_expired_closed_deals(self, fake_session):
        from crm.models import Lead
        from linkedin.tasks.check_messages import REPLY_AFTER_CLOSE_DAYS, _tracked_deals

        _make_connected(fake_session)
        Lead.objects.filter(public_identifier="alice").update(
            urn="urn:li:fsd_profile:ALICE",
        )
        set_profile_state(
            fake_session, "alice",
            ProfileState.COMPLETED.value, outcome="unresponsive",
        )
        Deal.objects.filter(lead__public_identifier="alice").update(
            update_date=timezone.now() - timedelta(days=REPLY_AFTER_CLOSE_DAYS + 1),
        )

        tracked = _tracked_deals(fake_session.campaign)
        assert not any(d.lead.public_identifier == "alice" for d in tracked)
