"""Issue #105 on the camp's kiosk: the coordinator who handed a computer over may lose their account
while the computer is still locked. The session stays (it is the camp's record) and the unlock page
asks for another coordinator instead of failing."""

from django.urls import reverse

from events.models import ParticipantSession

from .base import PASSWORD
from .test_audit_flows import KioskFixture


class StarterAccountDeletedTests(KioskFixture):
    def setUp(self):
        super().setUp()
        self.session = ParticipantSession.objects.get(interview=self.interview)
        self.coord1.delete()

    def test_the_session_stays_without_its_starter(self):
        self.session.refresh_from_db()
        self.assertIsNone(self.session.started_by)

    def test_the_unlock_page_asks_for_another_coordinator(self):
        response = self.client.get(reverse("kiosk:unlock"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["other"])
        self.assertContains(response, 'name="username"')

    def test_unlocking_without_a_username_is_an_error_message_not_a_crash(self):
        response = self.client.post(reverse("kiosk:unlock"), {"password": "x"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["error"])


class StarterAccountDeletedRecoveryTests(StarterAccountDeletedTests):
    """Codex review of #105: recovery by a replacement coordinator, end to end."""

    def unlock_as(self, user):
        return self.client.post(reverse("kiosk:unlock"), {"otra": "1", "username": user.email, "password": PASSWORD})

    def test_a_coordinator_not_assigned_to_the_camper_is_refused(self):
        response = self.unlock_as(self.coord2)
        self.assertEqual(response.status_code, 200)
        self.session.refresh_from_db()
        self.assertNotEqual(self.session.state, ParticipantSession.State.CLOSED)

    def test_the_reassigned_coordinator_recovers_the_computer(self):
        participant = self.interview.participant
        participant.coordinator = self.m_coord2
        participant.save(update_fields=["coordinator"])
        response = self.unlock_as(self.coord2)
        self.assertEqual(response.status_code, 302)
        self.session.refresh_from_db()
        self.assertEqual(self.session.state, ParticipantSession.State.CLOSED)
        self.assertEqual(self.session.end_reason, ParticipantSession.EndReason.UNLOCKED)

    def test_a_missing_email_points_at_the_email_field(self):
        response = self.client.post(reverse("kiosk:unlock"), {"password": "x"})
        self.assertContains(response, 'href="#username"')
        self.assertContains(response, "Escribe tu correo electrónico")

    def test_reversing_the_migration_now_is_refused_with_the_reason(self):
        import importlib

        from django.apps import apps as live_apps
        preflight = importlib.import_module("events.migrations.0020_issue_105_account_deletion").refuse_if_accounts_were_deleted
        with self.assertRaisesMessage(RuntimeError, "events.ParticipantSession.started_by: 1"):
            preflight(live_apps, None)
