"""WSGI config for Elections Center."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "elections_center.settings")
application = get_wsgi_application()
