"""Issue #105 on the camp's kiosk: the coordinator who handed a computer over may lose their account
while the computer is still locked. The session stays (it is the camp's record) and the unlock page
asks for another coordinator instead of failing."""

from django.urls import reverse

from events.models import ParticipantSession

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
