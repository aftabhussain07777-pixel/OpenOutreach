# tests/test_message_templates.py
import pytest

from linkedin.message_templates import (
    render_message_template,
    template_for_step,
)
from linkedin.models import Campaign
from tests.factories import DealFactory, LeadFactory


@pytest.mark.django_db
class TestRenderMessageTemplate:
    def _deal(self, **lead_kwargs):
        campaign = Campaign.objects.create(
            name="Template Test", booking_link="https://cal.com/test",
        )
        lead = LeadFactory(**lead_kwargs)
        return DealFactory(lead=lead, campaign=campaign), campaign

    def test_replaces_known_placeholders(self):
        deal, campaign = self._deal(
            first_name="Alice", last_name="Smith", industry="Marketing",
        )
        rendered = render_message_template(
            "Hi {first_name} ({industry}), book {booking_link}", deal, campaign,
        )
        assert rendered == "Hi Alice (Marketing), book https://cal.com/test"

    def test_first_name_falls_back_to_there(self):
        deal, campaign = self._deal()
        assert render_message_template("Hi {first_name}", deal, campaign) == "Hi there"

    def test_unknown_placeholder_left_visible(self):
        deal, campaign = self._deal(first_name="Alice")
        rendered = render_message_template("Hi {first_name} {typo}", deal, campaign)
        assert rendered == "Hi Alice {typo}"

    def test_strips_trailing_whitespace(self):
        deal, campaign = self._deal(first_name="Alice")
        rendered = render_message_template("Line one   \n{first_name}  ", deal, campaign)
        assert rendered == "Line one\nAlice"


@pytest.mark.django_db
class TestTemplateForStep:
    def _deal(self, count: int):
        campaign = Campaign.objects.create(
            name="Step Test",
            first_message_template="first",
            follow_up_template="second",
        )
        deal = DealFactory(lead=LeadFactory(), campaign=campaign)
        deal.unanswered_follow_up_count = count
        return deal, campaign

    def test_step_zero_uses_first_message(self):
        deal, campaign = self._deal(0)
        assert template_for_step(campaign, deal) == "first"

    def test_step_one_uses_follow_up(self):
        deal, campaign = self._deal(1)
        assert template_for_step(campaign, deal) == "second"

    def test_later_steps_have_no_template(self):
        deal, campaign = self._deal(2)
        assert template_for_step(campaign, deal) == ""
