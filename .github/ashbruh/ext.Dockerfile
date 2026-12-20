# Upstream's image, switched to the fork's settings (which add yamtrack_ext and
# its /api/ext/v1/ routes). manage.py, celery and gunicorn all honour this env.
FROM base
ENV DJANGO_SETTINGS_MODULE=yamtrack_ext.settings
