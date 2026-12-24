from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from gdpr.anonymizers import DeleteModelAnonymizer
from gdpr.loading import anonymizer_register
from tests.models import ContactForm, Customer
from tests.tests.data import CUSTOMER__KWARGS


class AnonymizeDataTests(TestCase):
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
