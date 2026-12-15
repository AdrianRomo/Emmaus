"""Issue #105: deleting an account must not silently delete the church's records.

The registry already says, for every relation to an account, whether its rows are the person's own
or the church's (``NOT_THEIRS``). A relation the church owns that is deleted together with the
account (``on_delete=CASCADE``) is the bug in #105. Until each one is decided (keep the row and
blank the account, ``SET_NULL``, or refuse the deletion, ``PROTECT``), it is listed by name in
``ACCOUNT_DELETION_PENDING``; anything else of that kind fails here.
"""

import unittest

from django.apps import apps
from django.test import SimpleTestCase, TestCase

from core.models import Church, PastoralNote
from cuenta_datos import registry
from events.tests.base import make_user


class GuardTests(SimpleTestCase):
    def test_no_church_record_is_deleted_with_an_account_unless_it_awaits_the_decision(self):
        """A new relation the church owns that cascades from the account fails here; a decision that lands
        (SET_NULL or PROTECT) fails here too until its entry leaves the pending list."""
        self.assertEqual(registry.church_records_deleted_with_an_account(),
                         sorted(registry.ACCOUNT_DELETION_PENDING))

    def test_a_new_cascading_church_record_is_reported(self):
        relation = ("core.PastoralNote", "author")
        reason = registry.ACCOUNT_DELETION_PENDING.pop(relation)
        self.addCleanup(registry.ACCOUNT_DELETION_PENDING.__setitem__, relation, reason)
        self.assertIn(relation, registry.church_records_deleted_with_an_account())
        self.assertNotIn(relation, registry.ACCOUNT_DELETION_PENDING)

    def test_every_pending_relation_is_the_churchs_names_a_real_column_and_says_why(self):
        for (label, name), reason in registry.ACCOUNT_DELETION_PENDING.items():
            self.assertIn((label, name), registry.NOT_THEIRS)
            apps.get_model(label)._meta.get_field(name)
            self.assertIn("#105", reason)


class PastoralNoteTests(TestCase):
    @unittest.expectedFailure  # #105: SET_NULL or PROTECT awaits the decision; remove this line when it lands
    def test_deleting_the_authors_account_keeps_the_note(self):
        """The issue's example: a pastor's note about a member is the church's record. Today deleting the
        author's account deletes the note; under either decision the note survives the attempt (SET_NULL) or
        the deletion is refused (PROTECT), and this test is rewritten for the chosen one."""
        church = Church.objects.create(name="Iglesia de prueba", slug="iglesia-prueba-105")
        author = make_user("autor-105@example.org")
        member = make_user("miembro-105@example.org")
        note = PastoralNote.objects.create(church=church, participant=member, author=author, body="Nota de prueba")
        author.delete()
        self.assertTrue(PastoralNote.objects.filter(pk=note.pk).exists())
