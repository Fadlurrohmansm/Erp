"""Run at deploy (railway-migrate.sh): import an order export passed privately through Railway variables.

ERP_PENDING_IMPORT_B64        base64 of the .xlsx file (never commit order data to the public repo)
ERP_PENDING_IMPORT_NAME       optional file name for the import history
ERP_PENDING_IMPORT_HPP_RATE   HPP %% for this import (overrides Pengaturan usaha; 0 = fill HPP later)

Idempotent: orders already recorded (by Order ID) are skipped, so redeploys import nothing twice.
Never fails the deploy; problems are printed to the deploy log.
"""
import base64
import binascii
import os
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand

from operations.models import BusinessSettings
from operations.platform_orders import import_all_branches, parse_platform_xlsx, rupiah


class Command(BaseCommand):
    help = 'Impor file pesanan yang dikirim lewat variabel ERP_PENDING_IMPORT_B64 (dipakai saat deploy).'

    def handle(self, **options):
        payload = os.environ.get('ERP_PENDING_IMPORT_B64', '').strip()
        if not payload:
            return
        name = os.environ.get('ERP_PENDING_IMPORT_NAME', 'impor-tertunda.xlsx')
        try:
            raw = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            self.stdout.write('Impor tertunda: ERP_PENDING_IMPORT_B64 bukan base64 yang valid.')
            return
        config = BusinessSettings.objects.filter(pk=1).first()
        rate = config.import_hpp_rate if config else None
        if os.environ.get('ERP_PENDING_IMPORT_HPP_RATE', '').strip():
            try:
                rate = Decimal(os.environ['ERP_PENDING_IMPORT_HPP_RATE'].strip())
            except InvalidOperation:
                self.stdout.write('Impor tertunda: ERP_PENDING_IMPORT_HPP_RATE bukan angka.')
                return
        user = get_user_model().objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
        if user is None:
            self.stdout.write('Impor tertunda: belum ada akun admin.')
            return
        try:
            result = import_all_branches(parse_platform_xlsx(raw), name, user, rate)
        except ValidationError as exc:
            self.stdout.write('Impor tertunda gagal: ' + '; '.join(exc.messages))
            return
        for line in result['lines']:
            self.stdout.write('Impor tertunda: ' + line)
        self.stdout.write(f"Impor tertunda selesai: {result['order_count']} pesanan, "
                          f"pendapatan bersih {rupiah(result['net_revenue'])} ({name}).")
