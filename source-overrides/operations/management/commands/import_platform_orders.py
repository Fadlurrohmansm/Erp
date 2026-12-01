"""Import an order-level delivery export (ShopeeFood XLSX) into every matching branch.

    python manage.py import_platform_orders pesanan.xlsx --dry-run
    python manage.py import_platform_orders pesanan.xlsx --hpp-rate 35 --user admin
    python manage.py import_platform_orders pesanan.xlsx --store 23285813=Kepanjen

Re-running with the same file is safe: orders already recorded (by Order ID) are skipped.
"""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from tenancy.models import Branch

from operations.models import BusinessSettings
from operations.platform_orders import import_all_branches, parse_platform_xlsx, rupiah


class Command(BaseCommand):
    help = 'Impor ekspor pesanan platform delivery (XLSX ShopeeFood) ke rekap harian per cabang.'

    def add_arguments(self, parser):
        parser.add_argument('path')
        parser.add_argument('--user', help='Username pencatat (default: superuser pertama).')
        parser.add_argument('--hpp-rate', type=Decimal, help='Estimasi HPP %% dari omzet bruto. Default: pengaturan HPP impor.')
        parser.add_argument('--store', action='append', default=[], metavar='STORE_ID=CABANG',
                            help='Petakan Store ID ke nama cabang jika nama toko tidak cocok.')
        parser.add_argument('--dry-run', action='store_true', help='Tampilkan ringkasan tanpa menyimpan.')

    def handle(self, path, user=None, hpp_rate=None, store=(), dry_run=False, **options):
        with open(path, 'rb') as fh:
            raw = fh.read()
        overrides = {}
        for item in store:
            store_id, _, name = item.partition('=')
            branch = Branch.objects.filter(name__iexact=name.strip()).first()
            if not branch:
                raise CommandError(f'Cabang "{name}" tidak ditemukan.')
            overrides[store_id.strip()] = branch
        if hpp_rate is None:
            config = BusinessSettings.objects.filter(pk=1).first()
            hpp_rate = config.import_hpp_rate if config else None
        User = get_user_model()
        account = User.objects.get(username=user) if user else User.objects.filter(is_superuser=True).order_by('pk').first()
        if account is None and not dry_run:
            raise CommandError('Tidak ada superuser. Berikan --user.')
        try:
            parsed = parse_platform_xlsx(raw)
            result = import_all_branches(parsed, str(path).replace('\\', '/').rsplit('/', 1)[-1], account,
                                         hpp_rate, overrides, dry_run)
        except ValidationError as exc:
            raise CommandError('; '.join(exc.messages))
        for line in result['lines']:
            self.stdout.write(line)
        verb = 'Akan diimpor' if dry_run else 'Diimpor'
        self.stdout.write(self.style.SUCCESS(
            f"{verb}: {result['order_count']} pesanan selesai, pendapatan bersih {rupiah(result['net_revenue'])}."))
