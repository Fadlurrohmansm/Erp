"""
WSGI config for config project.

It exposes the WSGI callable as a module-level variable named ``application``.
The web process also runs the once-a-minute "absen & mulai shift" reminder check.
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

application = get_wsgi_application()

if os.environ.get('ERP_OPENING_REMINDERS', '1') != '0':
    from core.opening_reminders import start_loop
    start_loop()
