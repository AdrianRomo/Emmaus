"""Issue #105: deleting an account must not silently delete the church's records.

``cuenta_datos/registry.py`` says whose each relation to an account is. One the church owns may not cascade
from the account unless it is listed, with its reason, as accepted or pending. ``DECISIONS`` holds the
owner's decisions of 2026-12-15; ``INDIRECT`` what still goes with the account through another record."""

from importlib import import_module
from pathlib import Path

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import models
from django.db.models import ProtectedError
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from core.models import AIDraft, Church, FollowUpRequest, ParticipantQuestion, PastoralNote, QuestionResponse, cascade_unless_answered
from core.templatetags.core_extras import account_name
from cuenta_datos import registry
from events.models import ParticipantSession
from events.tests.base import PASSWORD, make_user
from events.tests.test_audit_flows import KioskFixture

DECISIONS = {
    ("core.PastoralNote", "author"): models.SET_NULL,
    ("core.AIDraft", "generated_by"): models.SET_NULL,
    ("core.QuestionResponse", "responder"): models.SET_NULL,
    ("events.ParticipantSession", "started_by"): models.SET_NULL,
    ("core.PastoralNote", "participant"): models.PROTECT,
    ("core.FollowUpRequest", "participant"): models.PROTECT,
    ("core.ParticipantQuestion", "participant"): cascade_unless_answered,
}
INDIRECT = {
    "core.LessonProgress", "core.ReflectionAnswer",  # the member's own discipleship
    "events.MembershipAlias", "events.TutorAssignment",  # through EventMembership.user: the owner's open question in #105
}


class GuardTests(SimpleTestCase):
    def test_no_church_record_is_deleted_with_an_account_unless_it_was_decided(self):
        listed = {**registry.ACCOUNT_DELETION_ACCEPTED, **registry.ACCOUNT_DELETION_PENDING}
        self.assertEqual(registry.church_records_deleted_with_an_account(), sorted(listed))
        self.assertEqual(registry.ACCOUNT_DELETION_PENDING, {})
        for relation, reason in listed.items():
            self.assertIn(relation, registry.NOT_THEIRS)
            self.assertIn("#105", reason)

    def test_each_decision_is_what_the_model_does(self):
        for (label, name), rule in DECISIONS.items():
            field = apps.get_model(label)._meta.get_field(name)
            self.assertIs(field.remote_field.on_delete, rule, (label, name))

    def test_nothing_new_is_lost_through_another_record(self):
        reached, waiting = {}, [(get_user_model(), 0)]
        while waiting:
            model, depth = waiting.pop(0)
            for relation in model._meta.related_objects + tuple(f for f in model._meta.get_fields(include_hidden=True) if f.hidden and f.one_to_many):
                found = relation.related_model
                if getattr(relation, "on_delete", None) is models.CASCADE and found not in reached:
                    reached[found] = depth
                    waiting.append((found, depth + 1))
        self.assertEqual({model._meta.label for model, depth in reached.items() if depth}, INDIRECT)


class RecordsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.church = Church.objects.create(name="Iglesia de prueba", slug="iglesia-prueba-105")
        cls.staff, cls.member, cls.asker = (make_user(f"{name}-105@example.org") for name in ("equipo", "miembro", "pregunta"))
        cls.note = PastoralNote.objects.create(church=cls.church, participant=cls.member, author=cls.staff, body="Nota")
        cls.question = ParticipantQuestion.objects.create(church=cls.church, participant=cls.asker, question_text="¿?")

    def test_a_note_outlives_its_authors_account_and_the_page_says_so(self):
        preflight = import_module("core.migrations.0013_issue_105_account_deletion").refuse_if_accounts_were_deleted
        preflight(apps, None)  # nothing lost its account yet: the migration can be reversed
        self.staff.delete()
        self.note.refresh_from_db()
        self.assertIsNone(self.note.author)
        self.assertIn("cuenta eliminada", render_to_string("core/notes_list.html", {"notes": [self.note]}))
        with self.assertRaisesMessage(RuntimeError, "core.PastoralNote.author: 1"):
            preflight(apps, None)

    def test_the_account_a_note_or_a_follow_up_is_about_is_not_deleted(self):
        other = make_user("otro-105@example.org")
        FollowUpRequest.objects.create(church=self.church, participant=other, created_by=self.staff, reason="Motivo")
        for person in (self.member, other):
            with self.assertRaises(ProtectedError):
                person.delete()

    def test_an_account_whose_question_has_a_response_a_draft_or_both_is_not_deleted(self):
        for response, draft in ((True, False), (False, True), (True, True)):
            with self.subTest(response=response, draft=draft):
                kept = []
                if response:
                    kept.append(QuestionResponse.objects.create(question=self.question, responder=self.staff, response_body="R"))
                if draft:
                    kept.append(AIDraft.objects.create(church=self.church, related_question=self.question, generated_text="B"))
                with self.assertRaises(ProtectedError):
                    self.asker.delete()
                for row in kept:
                    row.refresh_from_db()
                    row.delete()

    def test_a_question_nobody_answered_goes_with_the_account_and_a_church_can_still_be_deleted(self):
        QuestionResponse.objects.create(question=self.question, responder=self.staff, response_body="R")
        self.church.delete()
        self.assertFalse(QuestionResponse.objects.exists())
        church = Church.objects.create(name="Otra", slug="otra-105")
        ParticipantQuestion.objects.create(church=church, participant=self.asker, question_text="¿?")
        self.asker.delete()
        self.assertFalse(ParticipantQuestion.objects.exists())

    def test_a_coordinator_without_a_name_is_shown_by_email_not_as_deleted(self):
        self.assertEqual(account_name(type(self.staff)(email="coord@example.org")), "coord@example.org")
        self.assertEqual(Path("templates/events/admin/sessions.html").read_text().count("ps.started_by|account_name"), 2)


class KioskTests(KioskFixture):
    """A computer still locked when the account of the coordinator who handed it over is deleted."""

    def setUp(self):
        super().setUp()
        self.session = ParticipantSession.objects.get(interview=self.interview)
        self.coord1.delete()

    def unlock(self, **data):
        response = self.client.post(reverse("kiosk:unlock"), data)
        self.session.refresh_from_db()
        return response

    def test_the_session_stays_and_its_migration_is_not_reversed(self):
        self.session.refresh_from_db()
        self.assertIsNone(self.session.started_by)
        preflight = import_module("events.migrations.0020_issue_105_account_deletion").refuse_if_accounts_were_deleted
        with self.assertRaisesMessage(RuntimeError, "events.ParticipantSession.started_by: 1"):
            preflight(apps, None)

    def test_another_coordinator_recovers_it_once_the_camper_is_theirs(self):
        self.assertContains(self.client.get(reverse("kiosk:unlock")), 'name="username"')
        login = {"otra": "1", "username": self.coord2.email, "password": PASSWORD}
        response = self.unlock(**login)
        self.assertNotEqual(self.session.state, ParticipantSession.State.CLOSED)
        self.assertContains(response, 'aria-describedby="password-error"')
        type(self.p1).objects.filter(pk=self.p1.pk).update(coordinator=self.m_coord2)
        self.assertEqual(self.unlock(**login).status_code, 302)
        self.assertEqual(self.session.end_reason, ParticipantSession.EndReason.UNLOCKED)

    def test_a_missing_email_is_reported_on_the_email_field_only_in_both_designs(self):
        response = self.unlock(password="x")
        for design in (True, False):
            context = {"ui_v2": design, **{key: response.context[key] for key in ("other", "error", "error_field")}}
            page = render_to_string("events/kiosk/unlock.html", context, request=response.wsgi_request)
            self.assertIn('href="#username"', page)
            self.assertIn('aria-describedby="username-error"', page)
            self.assertNotIn("password-error", page)
