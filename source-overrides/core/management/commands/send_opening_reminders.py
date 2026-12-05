from django.core.management.base import BaseCommand

from core.opening_reminders import send_due


class Command(BaseCommand):
    help = 'Kirim pengingat absen & mulai shift yang jatuh tempo sekarang (aman dipanggil tiap menit).'

    def handle(self, *args, **options):
        send_due()
