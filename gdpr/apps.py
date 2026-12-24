from django.apps import AppConfig


class GDPRConfig(AppConfig):
    name = 'gdpr'
    # Match the primary keys in the original migrations on every Django version.
    default_auto_field = 'django.db.models.AutoField'
