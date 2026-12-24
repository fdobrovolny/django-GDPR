from django.core.management.base import BaseCommand, CommandError
from tqdm import tqdm

from gdpr.loading import anonymizer_register


class Command(BaseCommand):
    help = 'Anonymize database data according to defined anonymizers in applications.'

    def add_arguments(self, parser):
        parser.add_argument('--models', help='Model names ("app_name.model_name") separated by commas.')

    def _anonymize(self, anonymizer, model):
        qs = model.objects.all().order_by('pk')
        size = anonymizer.chunk_size
        with tqdm(total=qs.count(), desc=model._meta.label_lower, file=self.stdout) as progress:
            if not anonymizer.can_anonymize_qs:
                for obj in qs.iterator(chunk_size=size):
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
        for name, cls in registered.items():
            if name in selected:
                self._anonymize(cls, cls.Meta.model)
        self.stdout.write('Data was anonymized')
