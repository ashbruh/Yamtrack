"""Test settings: upstream's test settings plus this app and its URLs."""

from config.test_settings import *  # noqa: F403
from config.test_settings import INSTALLED_APPS

INSTALLED_APPS = [*INSTALLED_APPS, "yamtrack_ext"]
ROOT_URLCONF = "yamtrack_ext.root_urls"
