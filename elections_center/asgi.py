"""ASGI config for Elections Center."""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "elections_center.settings")
application = get_asgi_application()
