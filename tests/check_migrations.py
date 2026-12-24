"""Exercise the data migration on a fresh, isolated SQLite connection."""
import django
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone


def main():
    settings.configure(
        INSTALLED_APPS=['django.contrib.contenttypes', 'gdpr'],
        DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}},
        DEFAULT_AUTO_FIELD='django.db.models.BigAutoField',
        USE_TZ=True,
        SECRET_KEY='migration-test',
    )
    django.setup()
    from gdpr.enums import LegalReasonState
    from gdpr.models import LegalReason

    executor = MigrationExecutor(connection)
    old = executor.migrate([('gdpr', '0006_auto_20190228_0725')]).apps
    content_type = old.get_model('contenttypes', 'ContentType').objects.create(app_label='demo', model='customer')
    for active in (True, False):
        old.get_model('gdpr', 'LegalReason').objects.create(
            issued_at=timezone.now(), purpose_slug='marketing', is_active=active,
            source_object_content_type=content_type, source_object_id=str(active),
        )

    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    states = {reason.source_object_id: reason.state for reason in LegalReason.objects.all()}
    assert states == {'True': LegalReasonState.ACTIVE, 'False': LegalReasonState.EXPIRED}, states
    assert LegalReason._meta.pk.get_internal_type() == 'AutoField'


if __name__ == '__main__':
    main()
