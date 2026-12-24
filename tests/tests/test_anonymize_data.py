from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models.signals import pre_delete
from django.test import TestCase, override_settings

from gdpr.anonymizers import DeleteModelAnonymizer
from gdpr.loading import anonymizer_register
from gdpr.models import AnonymizedData
from gdpr.utils import is_reversion_installed
from tests.models import ChildE, ContactForm, Customer, Email
from tests.tests.data import CUSTOMER__BIRTH_DATE, CUSTOMER__KWARGS


class AnonymizeDataTests(TestCase):
    def test_marker_failure_rolls_back_only_the_current_object(self):
        first = ContactForm.objects.create(email='first@example.org', full_name='First')
        form = ContactForm.objects.create(email='me@example.org', full_name='A Name')
        inactive = AnonymizedData.objects.create(object=form, field='full_name', is_active=False)

        with self.assertRaises(ValidationError):
            call_command('anonymize_data', models='tests.contactform', stdout=StringIO())

        self.assertNotEqual(ContactForm.objects.get(pk=first.pk).email, first.email)
        self.assertEqual(AnonymizedData.objects.filter_source_instance_active(first).count(), 2)
        stored = ContactForm.objects.get(pk=form.pk)
        self.assertEqual((stored.email, stored.full_name), (form.email, form.full_name))
        self.assertEqual(AnonymizedData.objects.get(object_id=str(form.pk)), inactive)
        inactive.refresh_from_db()
        self.assertFalse(inactive.is_active)

    def test_only_selected_model_is_anonymized(self):
        customer = Customer.objects.create(**CUSTOMER__KWARGS)
        form = ContactForm.objects.create(email='me@example.org', full_name='A Name')
        call_command('anonymize_data', models='tests.ContactForm', stdout=StringIO())
        form.refresh_from_db()
        self.assertNotEqual(form.email, 'me@example.org')
        self.assertEqual(Customer.objects.get().first_name, customer.first_name)

    def test_invalid_selection_fails_before_writes(self):
        form = ContactForm.objects.create(email='me@example.org', full_name='A Name')
        for selection in ('', 'tests.contactform,tests.unknown'):
            with self.assertRaises(CommandError):
                call_command('anonymize_data', models=selection, stdout=StringIO())
        self.assertEqual(ContactForm.objects.get().email, form.email)

    def test_deleting_multiple_batches_does_not_skip_rows(self):
        for i in range(5):
            ContactForm.objects.create(email=f'{i}@example.org', full_name='A Name')
        self.assertIn(ContactForm, anonymizer_register)
        with patch.dict(anonymizer_register.register_dict):
            class DeleteForms(DeleteModelAnonymizer):
                chunk_size = 2

                class Meta:
                    model = ContactForm

            call_command('anonymize_data', models='tests.contactform', stdout=StringIO())
        self.assertFalse(ContactForm.objects.exists())

    def test_parent_key_required_before_any_model_is_processed(self):
        customer = Customer.objects.create(**CUSTOMER__KWARGS)
        email = Email.objects.create(customer=customer, email='me@example.org')
        for options in ({}, {'models': 'tests.customer,tests.email'}):
            with self.assertRaisesRegex(CommandError, 'tests.email.*parent encryption key'):
                call_command('anonymize_data', stdout=StringIO(), **options)
            self.assertEqual(Customer.objects.get().first_name, customer.first_name)
            self.assertEqual(Email.objects.get().email, email.email)
            self.assertFalse(AnonymizedData.objects.exists())


@skipUnless(is_reversion_installed(), 'Django-reversion is not installed.')
class DeleteHistoryTests(TestCase):
    def delete_rows(self, target, cleanup=True):
        self.assertIn(target, anonymizer_register)
        with patch.dict(anonymizer_register.register_dict):
            class DeleteRows(DeleteModelAnonymizer):
                class Meta:
                    model = target
                    delete_reversion = cleanup

            call_command('anonymize_data', models=target._meta.label_lower, stdout=StringIO())

    def test_delete_history_includes_parents_and_respects_opt_out(self):
        from reversion import create_revision
        from reversion.models import Version

        with create_revision():
            ChildE.objects.create(name='Name', first_name='A', last_name='B', birth_date=CUSTOMER__BIRTH_DATE,
                                  note='Private')
            form = ContactForm.objects.create(email='me@example.org', full_name='A Name')
        self.assertEqual(Version.objects.count(), 6)
        self.delete_rows(ChildE)
        self.assertFalse(ChildE.objects.exists())
        self.assertEqual(Version.objects.count(), 1)
        self.delete_rows(ContactForm, cleanup=False)
        self.assertFalse(ContactForm.objects.exists())
        self.assertIn(form.email, Version.objects.get().serialized_data)

    def test_delete_and_history_cleanup_are_atomic(self):
        from reversion import create_revision
        from reversion.models import Version

        with create_revision():
            ContactForm.objects.create(email='me@example.org', full_name='A Name')

        def prevent_delete(**kwargs):
            raise RuntimeError('Deletion blocked')

        pre_delete.connect(prevent_delete, sender=ContactForm)
        try:
            with self.assertRaisesRegex(RuntimeError, 'Deletion blocked'):
                self.delete_rows(ContactForm)
        finally:
            pre_delete.disconnect(prevent_delete, sender=ContactForm)
        self.assertTrue(ContactForm.objects.exists())
        self.assertTrue(Version.objects.exists())
        self.delete_rows(ContactForm)
        self.assertFalse(ContactForm.objects.exists())
        self.assertFalse(Version.objects.exists())


class ArchiveRouter:
    def db_for_write(self, model, **hints):
        return 'archive'

    def db_for_read(self, model, **hints):
        return 'archive'


class SplitMarkerRouter(ArchiveRouter):
    def db_for_write(self, model, **hints):
        return 'default' if model is AnonymizedData else 'archive'


class ArchiveCommandTests(TestCase):
    databases = {'default', 'archive'}

    @override_settings(DATABASE_ROUTERS=[SplitMarkerRouter()])
    def test_split_markers_are_rejected_before_anonymizing(self):
        form = ContactForm.objects.create(email='me@example.org', full_name='A Name')
        with self.assertRaisesRegex(CommandError, 'marker writes'):
            call_command('anonymize_data', models='tests.contactform', stdout=StringIO())
        self.assertEqual(ContactForm.objects.using('archive').get().email, form.email)
        self.assertFalse(AnonymizedData.objects.using('default').exists())

    @override_settings(DATABASE_ROUTERS=[ArchiveRouter()])
    def test_marker_failure_rolls_back_on_routed_database(self):
        form = ContactForm.objects.create(email='me@example.org', full_name='A Name')
        inactive = AnonymizedData.objects.create(object=form, field='full_name', is_active=False)
        with self.assertRaises(ValidationError):
            call_command('anonymize_data', models='tests.contactform', stdout=StringIO())
        self.assertEqual(ContactForm.objects.using('archive').get().email, form.email)
        self.assertEqual(AnonymizedData.objects.using('archive').get(), inactive)


class ReplicaRouter(ArchiveRouter):
    def db_for_read(self, model, **hints):
        if model in (ContactForm, ChildE) or model._meta.model_name == 'version':
            return 'default'
        return 'archive'


class RevisionOnlyRouter(ReplicaRouter):
    def db_for_write(self, model, **hints):
        if model._meta.model_name != 'version':
            return 'archive'


class SplitRevisionRouter(ArchiveRouter):
    def db_for_write(self, model, **hints):
        return 'default' if model._meta.model_name == 'revision' else 'archive'


class ArchiveHistoryRouter:
    def db_for_write(self, model, **hints):
        if model._meta.app_label == 'reversion':
            return 'archive'


@skipUnless(is_reversion_installed(), 'Django-reversion is not installed.')
class ArchiveHistoryTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        from reversion import create_revision

        with patch.dict(anonymizer_register.register_dict):
            class DeleteChildren(DeleteModelAnonymizer):
                class Meta:
                    model = ChildE
                    delete_reversion = True

            self.anonymizer = DeleteChildren()

        for alias in ('default', 'archive'):
            with create_revision(using='archive'):
                ChildE.objects.using(alias).create(name=alias, first_name='A', last_name='B',
                                                   birth_date=CUSTOMER__BIRTH_DATE, note='Private')
        self.rows = ChildE.objects.using('archive')
        self.assertEqual(self.rows.get().pk, ChildE.objects.get().pk)

    @override_settings(DATABASE_ROUTERS=[ArchiveHistoryRouter()])
    def test_archive_delete_uses_write_database_and_model_alias_for_all_parents(self):
        from reversion.models import Version

        versions = Version.objects.using('archive')
        self.assertEqual(versions.filter(db='archive').count(), 5)
        self.assertEqual(versions.filter(db='default').count(), 5)

        def prevent_delete(**kwargs):
            self.assertFalse(versions.filter(db='archive').exists())
            raise RuntimeError('Deletion blocked')

        pre_delete.connect(prevent_delete, sender=ChildE)
        try:
            with self.assertRaisesRegex(RuntimeError, 'Deletion blocked'):
                self.anonymizer.anonymize_qs(self.rows.all())
        finally:
            pre_delete.disconnect(prevent_delete, sender=ChildE)
        self.assertTrue(self.rows.exists())
        self.assertEqual(versions.filter(db='archive').count(), 5)

        self.anonymizer.anonymize_qs(self.rows.all())
        self.assertFalse(self.rows.exists())
        self.assertTrue(ChildE.objects.exists())
        self.assertFalse(versions.filter(db='archive').exists())
        self.assertEqual(versions.filter(db='default').count(), 5)

    @override_settings(DATABASE_ROUTERS=[ReplicaRouter()])
    def test_individual_delete_uses_primary_for_child_and_parent_history(self):
        replica = ChildE.objects.get()
        self.assertEqual(replica._state.db, 'default')
        self.check_primary_delete(lambda: self.anonymizer.anonymize_obj(replica, fields=['__SELF__']))
        self.assertEqual(replica._state.db, 'default')

    @override_settings(DATABASE_ROUTERS=[RevisionOnlyRouter()])
    def test_batch_uses_revision_route_without_version_rule(self):
        self.check_primary_delete(lambda: self.anonymizer.anonymize_qs(self.rows.all()))

    def check_primary_delete(self, delete):
        from reversion.models import Version

        versions = Version.objects.using('archive').values_list('pk', 'serialized_data')
        untouched = list(versions.filter(db='default'))
        delete()
        self.assertFalse(self.rows.exists())
        self.assertTrue(ChildE.objects.using('default').exists())
        self.assertEqual(list(versions), untouched)

    @override_settings(DATABASE_ROUTERS=[ReplicaRouter()])
    def test_command_updates_primary_history_with_empty_replica(self):
        self.check_command_history()

    @override_settings(DATABASE_ROUTERS=[RevisionOnlyRouter()])
    def test_command_uses_revision_route_without_version_rule(self):
        self.check_command_history()

    def check_command_history(self):
        from reversion import create_revision
        from reversion.models import Version

        for alias in ('default', 'archive'):
            with create_revision(using='archive'):
                ContactForm.objects.using(alias).create(pk=42, email=f'{alias}@example.org', full_name='A Name')
        versions = Version.objects.using('archive').filter(object_id='42')
        untouched = versions.get(db='default').serialized_data
        self.assertFalse(Version.objects.using('default').exists())
        with patch.object(anonymizer_register[ContactForm].Meta, 'anonymize_reversion', True):
            call_command('anonymize_data', models='tests.contactform', stdout=StringIO())
        email = ContactForm.objects.using('archive').get().email
        self.assertNotEqual(email, 'archive@example.org')
        self.assertNotIn('archive@example.org', versions.get(db='archive').serialized_data)
        self.assertEqual(AnonymizedData.objects.using('archive').filter(is_active=True).count(), 2)
        self.assertEqual(versions.get(db='default').serialized_data, untouched)
        self.assertFalse(Version.objects.using('default').exists())

    @override_settings(DATABASE_ROUTERS=[SplitRevisionRouter()])
    def test_command_rejects_split_revision_storage_before_writes(self):
        form = ContactForm.objects.create(email='me@example.org', full_name='A Name')
        with patch.object(anonymizer_register[ContactForm].Meta, 'anonymize_reversion', True):
            with self.assertRaisesRegex(CommandError, 'reversion writes'):
                call_command('anonymize_data', models='tests.contactform', stdout=StringIO())
        self.assertEqual(ContactForm.objects.get().email, form.email)
        self.assertFalse(AnonymizedData.objects.exists())

    def test_split_storage_is_rejected_before_deleting_anything(self):
        from reversion import create_revision
        from reversion.models import Version

        with create_revision():
            self.rows.get().save(using='archive')
        self.assertEqual(Version.objects.filter(db='archive').count(), 5)
        with self.assertRaises(ImproperlyConfigured):
            self.anonymizer.anonymize_qs(self.rows.all())
        self.assertTrue(self.rows.exists())
        self.assertEqual(Version.objects.filter(db='archive').count(), 5)
