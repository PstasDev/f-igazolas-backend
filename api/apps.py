from django.apps import AppConfig


class ApiConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'api'

    def ready(self):
        from . import elozmenyek  # noqa: F401 - bekapcsolja az igazolások naplózását
        from . import kepek  # noqa: F401 - a törölt igazolás képe is törlődik
