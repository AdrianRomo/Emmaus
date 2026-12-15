"""Issue #105: deleting an account must not silently delete the church's records.

The registry already says, for every relation to an account, whether its rows are the person's own
or the church's (``NOT_THEIRS``). A relation the church owns may not be deleted together with the
account (``on_delete=CASCADE``) unless it is listed, with its reason, in ``ACCOUNT_DELETION_ACCEPTED``
(decided) or ``ACCOUNT_DELETION_PENDING`` (waiting); anything else of that kind fails here. The
owner's decisions for #105 are in ``DECISIONS`` below and in the migrations they came with.
"""

from django.apps import apps
from django.db import models
from django.db.models import ProtectedError
from django.test import SimpleTestCase, TestCase

from django.urls import reverse

from core.models import Church, FollowUpRequest, PastoralNote
from cuenta_datos import registry
from events.models import ParticipantSession
from events.tests.base import PASSWORD, make_user
from events.tests.test_audit_flows import KioskFixture


# The owner's decisions on #105 (2026-12-15): keep the church's record and blank the account, or
# refuse to delete the account while the record exists.
DECISIONS = {
    ("core.PastoralNote", "author"): models.SET_NULL,
    ("core.AIDraft", "generated_by"): models.SET_NULL,
    ("core.QuestionResponse", "responder"): models.SET_NULL,
    ("events.ParticipantSession", "started_by"): models.SET_NULL,
    ("core.PastoralNote", "participant"): models.PROTECT,
    ("core.FollowUpRequest", "participant"): models.PROTECT,
}


class GuardTests(SimpleTestCase):
    def test_no_church_record_is_deleted_with_an_account_unless_it_was_decided(self):
        """A new relation the church owns that cascades from the account fails here until it is decided."""
        self.assertEqual(registry.church_records_deleted_with_an_account(),
                         sorted({**registry.ACCOUNT_DELETION_ACCEPTED, **registry.ACCOUNT_DELETION_PENDING}))
        self.assertEqual(registry.ACCOUNT_DELETION_PENDING, {})

    def test_a_new_cascading_church_record_is_reported(self):
        relation = ("admin.LogEntry", "user")
        reason = registry.ACCOUNT_DELETION_ACCEPTED.pop(relation)
        self.addCleanup(registry.ACCOUNT_DELETION_ACCEPTED.__setitem__, relation, reason)
        self.assertIn(relation, registry.church_records_deleted_with_an_account())
        self.assertNotIn(relation, {**registry.ACCOUNT_DELETION_ACCEPTED, **registry.ACCOUNT_DELETION_PENDING})

    def test_every_listed_relation_is_the_churchs_names_a_real_column_and_says_why(self):
        listed = {**registry.ACCOUNT_DELETION_ACCEPTED, **registry.ACCOUNT_DELETION_PENDING}
        self.assertEqual(set(registry.ACCOUNT_DELETION_ACCEPTED) & set(registry.ACCOUNT_DELETION_PENDING), set())
        for (label, name), reason in listed.items():
            self.assertIn((label, name), registry.NOT_THEIRS)
            apps.get_model(label)._meta.get_field(name)
            self.assertIn("#105", reason)

    def test_each_decision_is_what_the_model_does(self):
        for (label, name), rule in DECISIONS.items():
            field = apps.get_model(label)._meta.get_field(name)
            self.assertIs(field.remote_field.on_delete, rule, (label, name))
            if rule is models.SET_NULL:
                self.assertTrue(field.null, (label, name))


class PastoralNoteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.church = Church.objects.create(name="Iglesia de prueba", slug="iglesia-prueba-105")
        cls.author = make_user("autor-105@example.org")
        cls.member = make_user("miembro-105@example.org")
        cls.note = PastoralNote.objects.create(church=cls.church, participant=cls.member, author=cls.author,
                                               body="Nota de prueba")

    def test_deleting_the_authors_account_keeps_the_note_without_an_author(self):
        """The issue's example: a pastor's note is the church's record; the author's account may leave."""
        self.author.delete()
        self.note.refresh_from_db()
        self.assertIsNone(self.note.author)
        self.assertEqual(self.note.body, "Nota de prueba")

    def test_deleting_the_account_of_the_person_a_note_is_about_is_refused(self):
        """Removal of a pastoral record follows the retention process (#76), not account deletion."""
        with self.assertRaises(ProtectedError):
            self.member.delete()
        self.assertTrue(PastoralNote.objects.filter(pk=self.note.pk).exists())

    def test_deleting_the_account_of_the_person_a_follow_up_is_about_is_refused(self):
        other = make_user("otro-105@example.org")
        FollowUpRequest.objects.create(church=self.church, participant=other, created_by=self.author, reason="Motivo")
        with self.assertRaises(ProtectedError):
            other.delete()


class DeletedAccountShownTests(PastoralNoteTests):
    def test_a_note_whose_author_account_is_gone_says_so(self):
        from django.template.loader import render_to_string
        self.author.delete()
        self.note.refresh_from_db()
        html = render_to_string("core/notes_list.html", {"notes": [self.note], "page_obj": None})
        self.assertIn("cuenta eliminada", html)


class RollbackTests(PastoralNoteTests):
    """Codex review of #105: reversing core 0013 restores NOT NULL, which rows whose account was deleted
    cannot satisfy. The reversal refuses with an explanation instead of an IntegrityError."""

    def preflight(self):
        import importlib

        return importlib.import_module("core.migrations.0013_issue_105_account_deletion").refuse_if_accounts_were_deleted

    def test_reversing_before_any_account_was_deleted_is_allowed(self):
        from django.apps import apps as live_apps
        self.preflight()(live_apps, None)

    def test_reversing_after_an_account_was_deleted_is_refused_with_the_reason(self):
        from django.apps import apps as live_apps
        self.author.delete()
        with self.assertRaisesMessage(RuntimeError, "core.PastoralNote.author: 1"):
            self.preflight()(live_apps, None)


class SessionsPageTests(SimpleTestCase):
    def test_a_coordinator_without_a_name_is_shown_by_email_not_as_deleted(self):
        from types import SimpleNamespace

        from core.templatetags.core_extras import account_name
        person = SimpleNamespace(get_full_name=lambda: "", email="coord@example.org")
        self.assertEqual(account_name(person), "coord@example.org")
        page = (__import__("pathlib").Path("templates/events/admin/sessions.html")).read_text()
        self.assertNotIn("ps.started_by.get_full_name", page)
        self.assertEqual(page.count("ps.started_by|account_name"), 2)  # both variants


# The camp's kiosk: the coordinator who handed a computer over may lose their account while it is
# still locked. The session stays (it is the camp's record) and another coordinator recovers it.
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
