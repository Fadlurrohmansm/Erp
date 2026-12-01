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
from django.db import transaction

from tenancy.models import Branch
from tenancy.scope import current_branch

from operations.csv_import import commit_import
from operations.models import BusinessSettings
from operations.platform_orders import branch_draft, parse_platform_xlsx, resolve_branches
from operations.services import money


def rp(value):
    return f'Rp{Decimal(value):,.0f}'.replace(',', '.')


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
        try:
            parsed = parse_platform_xlsx(raw)
        except ValidationError as exc:
            raise CommandError('; '.join(exc.messages))
        overrides = {}
        for item in store:
            store_id, _, name = item.partition('=')
            branch = Branch.objects.filter(name__iexact=name.strip()).first()
            if not branch:
                raise CommandError(f'Cabang "{name}" tidak ditemukan.')
            overrides[store_id.strip()] = branch
        mapping = resolve_branches(parsed['stores'], overrides)
        missing = [f'{sid} ({parsed["stores"][sid]})' for sid, b in mapping.items() if b is None]
        if missing:
            raise CommandError('Toko tanpa cabang: ' + ', '.join(missing) + '. Gunakan --store STORE_ID=NamaCabang.')

        if hpp_rate is None:
            config = BusinessSettings.objects.filter(pk=1).first()
            hpp_rate = config.import_hpp_rate if config else None
        if hpp_rate is None and not dry_run:
            raise CommandError('Persentase HPP impor belum diatur. Berikan --hpp-rate (0 jika HPP diisi belakangan).')
        if not dry_run:
            User = get_user_model()
            account = User.objects.get(username=user) if user else User.objects.filter(is_superuser=True).order_by('pk').first()
            if account is None:
                raise CommandError('Tidak ada superuser. Berikan --user.')

        grand = Decimal(0)
        count = 0
        for branch in sorted({b for b in mapping.values()}, key=lambda b: b.name):
            token = current_branch.set(branch.pk)
            try:
                try:
                    draft = branch_draft(parsed, branch, mapping)
                except ValidationError as exc:
                    self.stdout.write(f'[{branch.name}] dilewati: {"; ".join(exc.messages)}')
                    continue
                for row in draft['rows']:
                    self.stdout.write(f"[{branch.name}] {row['date']} {row['channel']}: {row['order_count']} pesanan, "
                                      f"omzet {rp(row['subtotal'])}, bersih {rp(row['net_revenue'])}")
                    grand += Decimal(row['net_revenue'])
                    count += row['order_count']
                if draft['skipped']:
                    self.stdout.write(f'[{branch.name}] {draft["skipped"]} pesanan batal dicatat tanpa pendapatan.')
                for note in (n for n in draft['notes'] if n not in draft['store_notes']):
                    self.stdout.write(f'[{branch.name}] {note}')
                if dry_run:
                    continue
                draft['filename'] = str(path).replace('\\', '/').rsplit('/', 1)[-1][:255]
                draft['hpp_rate'] = str(hpp_rate)
                costs = [money(Decimal(r['subtotal']) * hpp_rate / 100) for r in draft['rows']]
                try:
                    with transaction.atomic():
                        commit_import(draft, costs, account, estimated=bool(hpp_rate))
                except ValidationError as exc:
                    raise CommandError(f'[{branch.name}] ' + '; '.join(exc.messages))
            finally:
                current_branch.reset(token)
        verb = 'Akan diimpor' if dry_run else 'Diimpor'
        self.stdout.write(self.style.SUCCESS(f'{verb}: {count} pesanan selesai, pendapatan bersih {rp(grand)}.'))
