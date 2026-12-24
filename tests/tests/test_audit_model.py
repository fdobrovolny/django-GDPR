from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from gdpr.models import AnonymizedData
from tests.models import Customer


class AuditModelTests(TestCase):
    def setUp(self):
        self.row = AnonymizedData.objects.create(
            field='first_name', content_type=ContentType.objects.get_for_model(Customer), object_id='1'
        )

    def test_pending_edits_survive_while_unchanged_arguments_preserve_concurrent_updates(self):
        row = self.row
        before = row.changed_at
        row.change(field='last_name')
        row.is_active = False
        AnonymizedData.objects.update(object_id='2')
        row.change_and_save(update_only_changed_fields=True, object_id='1', pk=row.pk)
        row.refresh_from_db()
        self.assertEqual(row.field, 'last_name')
        self.assertFalse(row.is_active)
        self.assertEqual(row.object_id, '2')
        self.assertGreater(row.changed_at, before)

    def test_partial_save_and_refresh_only_reset_selected_values(self):
        row = AnonymizedData.objects.get()
        row.is_active = False
        row.field = 'last_name'
        row.save(update_fields=['field'])
        AnonymizedData.objects.update(field='email', object_id='2')
        row.refresh_from_db(fields=['object_id'])
        AnonymizedData.objects.update(object_id='3')
        row.change_and_save(update_only_changed_fields=True)
        row.refresh_from_db()
        self.assertFalse(row.is_active)
        self.assertEqual(row.field, 'email')
        self.assertEqual(row.object_id, '3')
        AnonymizedData.objects.update(field='other')
        row.change_and_save(update_only_changed_fields=True)
        self.assertEqual(AnonymizedData.objects.get().field, 'other')

    def test_deferred_reads_and_assignments(self):
        with self.assertNumQueries(1):
            row = AnonymizedData.objects.only('pk').get()
        row.is_active = False
        self.assertEqual(row.field, 'first_name')
        AnonymizedData.objects.update(field='email')
        row.change_and_save(update_only_changed_fields=True, object_id='2')
        row.refresh_from_db()
        self.assertEqual(row.field, 'email')
        self.assertFalse(row.is_active)
        self.assertEqual(row.object_id, '2')
