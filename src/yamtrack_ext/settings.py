"""Production settings: upstream's settings plus this app and its URLs."""

from config.settings import *  # noqa: F403
from config.settings import INSTALLED_APPS

INSTALLED_APPS = [*INSTALLED_APPS, "yamtrack_ext"]
ROOT_URLCONF = "yamtrack_ext.root_urls"
