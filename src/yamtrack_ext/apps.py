from django.apps import AppConfig


class YamtrackExtConfig(AppConfig):
    """App config for the fork's API extras."""

    name = "yamtrack_ext"
    verbose_name = "Yamtrack API extras"
    default_auto_field = "django.db.models.BigAutoField"
