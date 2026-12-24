from django.core.management.base import BaseCommand, CommandError
from django.db import router, transaction
from tqdm import tqdm

from gdpr.anonymizers import ModelAnonymizer
from gdpr.loading import anonymizer_register
from gdpr.models import AnonymizedData
from gdpr.utils import get_reversion_database


class Command(BaseCommand):
    help = 'Anonymize database data according to defined anonymizers in applications.'

    def add_arguments(self, parser):
        parser.add_argument('--models', help='Model names ("app_name.model_name") separated by commas.')

    def _anonymize(self, anonymizer, model):
        using = router.db_for_write(model)
        qs = model.objects.using(using).order_by('pk')
        if not anonymizer.can_anonymize_qs and (anonymizer.Meta.delete_reversion or anonymizer.Meta.anonymize_reversion):
            if get_reversion_database() != using:
                raise CommandError('Anonymization requires model and reversion writes on the same database.')
        size = anonymizer.chunk_size
        with tqdm(total=qs.count(), desc=model._meta.label_lower, file=self.stdout) as progress:
            if not anonymizer.can_anonymize_qs:
                for obj in qs.iterator(chunk_size=size):
                    if (router.db_for_write(model, instance=obj) != using
                            or router.db_for_write(AnonymizedData) != using):
                        raise CommandError('Anonymization requires model and marker writes on the same database.')
                    with transaction.atomic(using=using):
                        anonymizer().anonymize_obj(obj)
                    progress.update()
                return

            # Advance by primary key so deleting a batch cannot skip the next one.
            remaining = qs
            while keys := list(remaining.values_list('pk', flat=True)[:size]):
                anonymizer().anonymize_qs(qs.filter(pk__in=keys))
                progress.update(len(keys))
                remaining = qs.filter(pk__gt=keys[-1])

    def handle(self, models, *args, **options):
        registered = {cls.Meta.model._meta.label_lower: cls for cls in anonymizer_register}
        selected = set(registered) if models is None else {name.strip().lower() for name in models.split(',')}
        unknown = selected - registered.keys()
        if unknown:
            raise CommandError(f'Unknown or unregistered models: {sorted(unknown)}')
        # Related anonymizers normally receive their key from a parent.
        # Check the entire selection before processing even the first model.
        unsupported = sorted(
            name for name, cls in registered.items()
            if name in selected and not cls.can_anonymize_qs
            and cls.Meta.reversible_anonymization
            and cls.get_encryption_key is ModelAnonymizer.get_encryption_key
        )
        if unsupported:
            raise CommandError(
                f'Cannot anonymize {unsupported} independently without a parent encryption key. '
                'Use --models to select standalone anonymizers or implement get_encryption_key.'
            )
        for name, cls in registered.items():
            if name in selected:
                self._anonymize(cls, cls.Meta.model)
        self.stdout.write('Data was anonymized')
