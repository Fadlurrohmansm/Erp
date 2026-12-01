"""Order-level delivery exports (XLSX) such as the ShopeeFood order list.

The file carries one row per order and no item detail. Completed orders are
grouped into one daily recap per branch, exactly like the CSV/PDF imports, and
every order ID is stored in PlatformOrder so the same export can be uploaded
again without counting anything twice.
"""
import hashlib
import io
import re
from datetime import datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from tenancy.models import Branch

from .models import PlatformOrder

CHANNEL = 'ShopeeFood'
REQUIRED = {
    'Store ID', 'Store Name', 'Delivery Type', 'Order ID', 'Complete Time', 'Cancel Time', 'Order Status',
    'Cancel Reason', 'Food original price', 'Item discounts', 'Flash sale discount', 'Surcharge fee',
    'Merchant Prepaid Subsidy', 'Platform Flash Sale Subsidy', 'Food Voucher Subsidy', 'Food Direct Discount',
    'Transaction Amount', 'Earnings',
}
DISCOUNTS = ['Item discounts', 'Flash sale discount', 'Merchant Prepaid Subsidy', 'Food Voucher Subsidy', 'Food Direct Discount']
REVIEW = ['Surcharge fee', 'Platform Flash Sale Subsidy']
STATUSES = {'completed': 'completed', 'cancelled': 'cancelled', 'canceled': 'cancelled'}
BRAND = 'seblaksayank'


def is_platform_xlsx(raw):
    return raw[:4] == b'PK\x03\x04'


def _amount(value):
    from .csv_import import amount
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return amount('' if value is None else value)


def _time(value):
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value or '').strip()
        for fmt in ('%d %b %Y %H:%M', '%d %b %Y %H:%M:%S', '%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%Y-%m-%d %H:%M:%S'):
            try:
                moment = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            raise ValidationError(f'Waktu "{text}" tidak terbaca.')
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, timezone.get_default_timezone())
    return moment


def parse_platform_xlsx(raw):
    if len(raw) > 2 * 1024 * 1024:
        raise ValidationError('Ukuran XLSX maksimal 2 MB.')
    try:
        from openpyxl import load_workbook
        sheet = load_workbook(io.BytesIO(raw), read_only=True, data_only=True).worksheets[0]
        sheet.reset_dimensions()  # some platform exports store a wrong A1:A1 dimension
        rows = sheet.iter_rows(values_only=True)
        headers = [str(h).strip() if h is not None else '' for h in next(rows)]
    except StopIteration:
        raise ValidationError('XLSX kosong.')
    except Exception:
        raise ValidationError('XLSX tidak dapat dibaca. Unggah file asli hasil ekspor.')
    if not REQUIRED <= set(headers):
        raise ValidationError('Format XLSX belum didukung. Gunakan ekspor daftar pesanan ShopeeFood (kolom Order ID, Earnings, dll.) tanpa menghapus kolom. Untuk laporan POS gunakan halaman Impor POS.')
    orders, seen, stores = [], set(), {}
    today = timezone.localdate()
    for line, values in enumerate(rows, 2):
        if line > 10002:
            raise ValidationError('Maksimal 10.000 baris per file.')
        row = dict(zip(headers, values))
        if not any(v not in (None, '') for v in row.values()):
            continue
        try:
            ident = str(row['Order ID'] or '').strip()
            if not ident or ident in seen:
                raise ValidationError('Order ID kosong atau duplikat di dalam file.')
            seen.add(ident)
            status = STATUSES.get(str(row['Order Status'] or '').strip().lower())
            if status is None:
                raise ValidationError(f'Status "{row["Order Status"]}" belum didukung; hanya Completed atau Cancelled.')
            store_id = str(row['Store ID'] or '').strip()
            store_name = str(row['Store Name'] or '').strip()
            if not store_name:
                raise ValidationError('Store Name kosong.')
            stores.setdefault(store_id, store_name)
            moment = _time(row['Complete Time'] if status == 'completed' else row['Cancel Time'] or row['Complete Time'])
            day = timezone.localtime(moment).date()
            if day > today or day.year < 2000:
                raise ValidationError('Tanggal pesanan tidak valid atau di masa depan.')
            gross = _amount(row['Food original price'])
            if any(_amount(row[k]) for k in REVIEW):
                raise ValidationError('Surcharge fee/Platform Flash Sale Subsidy terisi dan perlu ditinjau manual.')
            voucher = sum((_amount(row[k]) for k in DISCOUNTS), Decimal(0))
            paid = _amount(row['Transaction Amount'])
            net = _amount(row['Earnings'])
            commission = paid - net
            other = gross - voucher - paid
            if commission < 0 or other < 0:
                raise ValidationError('Earnings lebih besar dari harga setelah potongan; angka tidak dipaksakan.')
        except ValidationError as exc:
            raise ValidationError(f'Baris {line}: {"; ".join(exc.messages)}')
        orders.append(dict(
            order_id=ident, store_id=store_id, store_name=store_name, status=status,
            event_time=moment.isoformat(), date=day.isoformat(),
            cancel_reason=str(row['Cancel Reason'] or '').strip()[:255],
            subtotal=str(gross), voucher_amount=str(voucher), commission_amount=str(commission),
            other_fees=str(other), net_revenue=str(net),
        ))
    if not orders:
        raise ValidationError('Tidak ada pesanan di file.')
    return dict(fingerprint=hashlib.sha256(raw).hexdigest(), channel=CHANNEL, orders=orders, stores=stores)


def _key(name):
    return re.sub(r'[^a-z0-9]', '', name.lower()).replace(BRAND, '')


def resolve_branches(stores, overrides=None):
    """Map store ID -> Branch: explicit override, earlier import, then branch name in store name."""
    overrides = overrides or {}
    branches = list(Branch.objects.all())
    previous = dict(PlatformOrder._base_manager.filter(store_id__in=list(stores)).exclude(store_id='')
                    .values_list('store_id', 'branch_id').distinct())
    result = {}
    for store_id, name in stores.items():
        if store_id in overrides:
            result[store_id] = overrides[store_id]
            continue
        if store_id in previous:
            result[store_id] = next((b for b in branches if b.pk == previous[store_id]), None)
            continue
        store = _key(name)
        matches = [b for b in branches if _key(b.name) and store and (_key(b.name) in store or store in _key(b.name))]
        result[store_id] = matches[0] if len(matches) == 1 else None
    return result


def _known(order_ids):
    """Order IDs already in the ERP: completed ones on a posted sale, cancelled ones at all."""
    known = {}
    for oid, status, sale_status, branch in PlatformOrder._base_manager.filter(
            channel_name=CHANNEL, order_id__in=order_ids).values_list('order_id', 'status', 'sale__status', 'branch__name'):
        if status == 'cancelled' or sale_status == 'posted':
            known[oid] = branch
    return known


def branch_draft(parsed, branch, mapping):
    """Build an import draft (same shape as csv_import.parse_csv) for one branch."""
    mine = [o for o in parsed['orders'] if mapping.get(o['store_id']) and mapping[o['store_id']].pk == branch.pk]
    notes = []
    for store_id, name in parsed['stores'].items():
        target = mapping.get(store_id)
        if target is not None and target.pk == branch.pk:
            continue
        count = sum(1 for o in parsed['orders'] if o['store_id'] == store_id)
        where = f'pilih cabang {target.name} lalu unggah file yang sama' if target else 'nama toko tidak cocok dengan cabang mana pun'
        notes.append(f'{count} pesanan toko {name} tidak diimpor ke cabang ini ({where}).')
    store_notes = list(notes)
    if not mine:
        raise ValidationError(f'File tidak berisi pesanan untuk cabang {branch.name}. ' + ' '.join(notes))
    known = _known([o['order_id'] for o in mine])
    fresh = [o for o in mine if o['order_id'] not in known]
    if known:
        notes.append(f'{len(known)} pesanan sudah pernah diimpor dan dilewati.')
    if not fresh:
        raise ValidationError(f'Semua {len(mine)} pesanan cabang {branch.name} di file ini sudah tercatat. Tidak ada yang diimpor ulang.')
    groups = {}
    completed = [o for o in fresh if o['status'] == 'completed']
    cancelled = [o for o in fresh if o['status'] == 'cancelled']
    for o in completed:
        g = groups.setdefault(o['date'], dict(date=o['date'], channel=CHANNEL, order_count=0, subtotal=Decimal(0),
                                              voucher_amount=Decimal(0), commission_amount=Decimal(0),
                                              other_fees=Decimal(0), net_revenue=Decimal(0), orders=[]))
        for field in ('subtotal', 'voucher_amount', 'commission_amount', 'other_fees', 'net_revenue'):
            g[field] += Decimal(o[field])
        g['order_count'] += 1
        g['orders'].append(o)
    residual = [o for o in completed if Decimal(o['other_fees'])]
    if residual:
        total = sum(Decimal(o['other_fees']) for o in residual)
        notes.append(f'{len(residual)} pesanan punya selisih potongan yang tidak dirinci file (total Rp{total:,.0f}); '
                     'dicatat sebagai Biaya lain agar pendapatan bersih sama dengan kolom Earnings.'.replace(',', '.'))
    if not groups and not cancelled:
        raise ValidationError('Tidak ada pesanan baru yang bisa diimpor.')
    # Order IDs, not the file hash, prevent double counting; a unique fingerprint lets the
    # same file be imported again after its recap was voided (e.g. to correct HPP).
    import uuid
    fingerprint = hashlib.sha256(f"{parsed['fingerprint']}:{branch.pk}:{uuid.uuid4()}".encode()).hexdigest()
    outlets = sorted({o['store_name'] for o in mine})
    return dict(
        fingerprint=fingerprint, channel=CHANNEL, outlet=', '.join(outlets), skipped=len(cancelled), notes=notes,
        store_notes=store_notes,
        cancelled_orders=cancelled,
        rows=[{k: str(v) if isinstance(v, Decimal) else v for k, v in g.items()} for _, g in sorted(groups.items())],
    )


def save_orders(draft, sales, batch):
    """Store order IDs after the daily recaps are posted. sales[i] belongs to draft['rows'][i]."""
    pairs = [(o, sale) for row, sale in zip(draft['rows'], sales) for o in row.get('orders', [])]
    pairs += [(o, None) for o in draft.get('cancelled_orders', [])]
    if not pairs:
        return
    known = _known([o['order_id'] for o, _ in pairs])
    if known:
        raise ValidationError(f'{len(known)} pesanan sudah tercatat oleh impor lain. Unggah ulang file untuk pratinjau baru.')
    for o, sale in pairs:
        values = dict(
            store_id=o['store_id'][:32], store_name=o['store_name'][:255], status=o['status'],
            event_time=datetime.fromisoformat(o['event_time']), cancel_reason=o['cancel_reason'],
            sale=sale, batch=batch, branch_id=batch.branch_id,
            **{k: Decimal(o[k]) for k in ('subtotal', 'voucher_amount', 'commission_amount', 'other_fees', 'net_revenue')},
        )
        PlatformOrder._base_manager.update_or_create(channel_name=CHANNEL, order_id=o['order_id'], defaults=values)


def import_all_branches(parsed, filename, user, hpp_rate, overrides=None, dry_run=False):
    """Import every store in the file into its branch. Returns a summary; raises ValidationError on a blocker."""
    from django.db import transaction
    from tenancy.scope import current_branch
    from .csv_import import commit_import
    from .services import money

    mapping = resolve_branches(parsed['stores'], overrides)
    missing = [f'{sid} ({parsed["stores"][sid]})' for sid, b in mapping.items() if b is None]
    if missing:
        names = ', '.join(Branch.objects.values_list('name', flat=True))
        raise ValidationError('Toko tanpa cabang: ' + ', '.join(missing) + '. Samakan nama cabang dengan nama toko. '
                              f'Cabang yang ada: {names}.')
    if hpp_rate is None and not dry_run:
        raise ValidationError('Persentase HPP impor belum diatur di Pengaturan usaha.')
    lines, count, net = [], 0, Decimal(0)
    for branch in sorted(set(mapping.values()), key=lambda b: b.name):
        token = current_branch.set(branch.pk)
        try:
            try:
                draft = branch_draft(parsed, branch, mapping)
            except ValidationError as exc:
                lines.append(f'[{branch.name}] dilewati: {"; ".join(exc.messages)}')
                continue
            for row in draft['rows']:
                lines.append(f"[{branch.name}] {row['date']} {row['channel']}: {row['order_count']} pesanan, "
                             f"omzet {rupiah(row['subtotal'])}, bersih {rupiah(row['net_revenue'])}")
                count += row['order_count']
                net += Decimal(row['net_revenue'])
            if draft['skipped']:
                lines.append(f'[{branch.name}] {draft["skipped"]} pesanan batal dicatat tanpa pendapatan.')
            lines += [f'[{branch.name}] {n}' for n in draft['notes'] if n not in draft['store_notes']]
            if dry_run:
                continue
            draft['filename'] = filename[:255]
            draft['hpp_rate'] = str(hpp_rate)
            costs = [money(Decimal(r['subtotal']) * hpp_rate / 100) for r in draft['rows']]
            try:
                with transaction.atomic():
                    commit_import(draft, costs, user, estimated=bool(hpp_rate))
            except ValidationError as exc:
                raise ValidationError(f'[{branch.name}] ' + '; '.join(exc.messages))
        finally:
            current_branch.reset(token)
    return dict(lines=lines, order_count=count, net_revenue=net)


def rupiah(value):
    return f'Rp{Decimal(value):,.0f}'.replace(',', '.')
