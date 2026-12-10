"""Laporan harian: everything that came in on one day, from Sayank POS and the delivery platforms.

Money by source (cash, QRIS, GrabFood, GoFood, ShopeeFood), the cashier shifts the POS reported, the
menu sold, and the POS voids and cash movements, for the day the owner picks.
"""
import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone

from .menu_sales import collect_menu_sales
from .models import PosEvent, Sale

ZERO = Decimal(0)
ONLINE = [('grabfood', 'GrabFood', '#59b996'), ('gofood', 'GoFood', '#d97880'), ('shopeefood', 'ShopeeFood', '#ee9556')]
OFFLINE_KEYS = {
    'cash': ('Tunai', '#1f8a4c'), 'qris': ('QRIS', '#3d6fb4'), 'transfer': ('Transfer', '#8c9daa'),
    'noncash': ('Non-tunai lain', '#8c9daa'), 'mixed': ('Campuran', '#8c9daa'), 'unknown': ('Belum diketahui', '#b8bdb5'),
}


def channel_key(name):
    return re.sub(r'[^a-z0-9]', '', (name or '').casefold())


def pick_day(value):
    try:
        day = date.fromisoformat(value)
        if 2000 <= day.year <= 2100:
            return day
    except (TypeError, ValueError):
        pass
    return timezone.localdate()


DAYS = ['Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu', 'Minggu']
MONTHS = ['Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni', 'Juli', 'Agustus', 'September', 'Oktober',
          'November', 'Desember']


def long_date(day):
    return f'{DAYS[day.weekday()]}, {day.day} {MONTHS[day.month - 1]} {day.year}'


def money(value):
    try:
        return Decimal(str(value or 0))
    except (ArithmeticError, ValueError):
        return ZERO


def clock(value):
    try:
        return datetime.fromisoformat(str(value)).strftime('%H.%M')
    except (TypeError, ValueError):
        return ''


def who(value, fallback=''):
    return str(value.get('name') or fallback)[:60] if isinstance(value, dict) else fallback


def offline_payments(sales):
    """Cash / QRIS / other for Offline sales: POS split first, then an XLSX import, then the sale's method."""
    buckets = {key: ZERO for key in OFFLINE_KEYS}
    receipts = 0
    for sale in sales:
        if sale.has_manual_payments:
            buckets['cash'] += sale.manual_cash or ZERO
            buckets['qris'] += sale.manual_qris or ZERO
            receipts += sale.order_count
            continue
        record = getattr(sale, 'pos_cost_import', None)
        payments = record.payments if record is not None else None
        if payments:
            for key in buckets:
                buckets[key] += money(payments.get(key, {}).get('amount'))
            receipts += sum(int(p.get('orders') or 0) for p in payments.values() if isinstance(p, dict))
            continue
        key = sale.payment_method if sale.payment_method in ('cash', 'qris', 'transfer') else 'unknown'
        buckets[key] += sale.subtotal
        receipts += sale.order_count
    return buckets, receipts


def sources(day):
    """Each place money came from on `day`, with what actually arrives (after platform fees)."""
    sales = list(Sale.objects.select_related('pos_cost_import').filter(date=day, status='posted'))
    offline = [s for s in sales if channel_key(s.channel_name) == 'offline']
    buckets, receipts = offline_payments(offline)
    rows = []
    for key, amount in buckets.items():
        if key in ('cash', 'qris') or amount:
            label, color = OFFLINE_KEYS[key]
            rows.append({'key': key, 'name': label, 'color': color, 'amount': amount, 'gross': amount,
                         'fees': ZERO, 'orders': None, 'cash': key == 'cash', 'online': False})
    for key, label, color in ONLINE:
        mine = [s for s in sales if channel_key(s.channel_name) == key]
        gross = sum((s.subtotal for s in mine), ZERO)
        net = sum((s.net_revenue for s in mine), ZERO)
        rows.append({'key': key, 'name': label, 'color': color, 'amount': net, 'gross': gross, 'fees': gross - net,
                     'orders': sum(s.order_count for s in mine), 'cash': False, 'online': True})
    known = {'offline', *(k for k, _, _ in ONLINE)}
    others = [s for s in sales if channel_key(s.channel_name) not in known]
    if others:
        gross = sum((s.subtotal for s in others), ZERO)
        net = sum((s.net_revenue for s in others), ZERO)
        rows.append({'key': 'other', 'name': 'Kanal lainnya', 'color': '#8c9daa', 'amount': net, 'gross': gross,
                     'fees': gross - net, 'orders': sum(s.order_count for s in others), 'cash': False, 'online': True})
    total = sum((r['amount'] for r in rows), ZERO)
    peak = max((r['amount'] for r in rows), default=ZERO)
    for row in rows:
        row['share'] = row['amount'] / total * 100 if total else ZERO
        row['width'] = f'{(row["amount"] / peak * 100) if peak else 0:.2f}'
    cash = sum((r['amount'] for r in rows if r['cash']), ZERO)
    online = [r for r in rows if r['online']]
    # what the bank account receives: every non-cash payment, platforms after their fees. Payments recorded
    # as unknown or mixed (cash and QRIS not split) stay out of both cash and bank, and are shown apart.
    bank_rows = [r for r in rows if r['key'] not in ('cash', 'unknown', 'mixed')]
    bank = sum((r['amount'] for r in bank_rows), ZERO)
    for row in bank_rows:
        row['bank_share'] = f'{(row["amount"] / bank * 100) if bank else 0:.3f}'
    return {
        'bank': bank, 'bank_rows': bank_rows, 'unclear': buckets['unknown'] + buckets['mixed'],
        'rows': rows, 'total': total, 'cash': cash, 'noncash': total - cash - buckets['unknown'],
        'unknown': buckets['unknown'], 'qris': buckets['qris'],
        'online_net': sum((r['amount'] for r in online), ZERO),
        'qris_online': buckets['qris'] + sum((r['amount'] for r in online), ZERO),
        'online_fees': sum((r['fees'] for r in online), ZERO),
        'orders': sum(s.order_count for s in sales), 'pos_receipts': receipts,
        'gross': sum((s.subtotal for s in sales), ZERO),
    }


def on_day(events, day):
    return events.filter(Q(occurred_at__date=day) | Q(occurred_at__isnull=True, received_at__date=day))


def late_sales(shift_ids):
    """Missed orders the owner entered after their shift had closed, per shift id.

    The shift's own totals were sent when it closed, so these are added on top: sales, cash or QRIS, and the cash
    the drawer should have held (which also moves the difference).
    """
    found = {}
    if not shift_ids:
        return found
    events = (PosEvent.objects.select_related('sale')
              .filter(type='sale.created', status='done', payload__addedAfterClose=True,
                      payload__shiftId__in=[str(i) for i in shift_ids]))
    for event in events:
        if event.sale_id and event.sale and event.sale.status == 'void':
            continue
        add = found.setdefault(str(event.payload.get('shiftId')),
                               {'count': 0, 'total': ZERO, 'cash': ZERO, 'qris': ZERO, 'notes': []})
        add['count'] += 1
        note = str(event.payload.get('lateNote') or '').strip()[:120]
        if note:
            add['notes'].append(note)
        add['total'] += money(event.payload.get('total'))
        for payment in event.payload.get('payments') or []:
            if payment.get('method') in ('cash', 'qris'):
                add[payment['method']] += money(payment.get('amount'))
    return found


def add_late(row, add):
    """Fold late_sales() for one shift into its report row."""
    if not add:
        return row
    row['sales_total'] += add['total']
    row['sales_count'] += add['count']
    row['cash_sales'] += add['cash']
    row['qris_sales'] += add['qris']
    if row.get('expected_cash') is not None:
        row['expected_cash'] += add['cash']
    if row.get('difference') is not None:
        row['difference'] -= add['cash']
    row['late_count'] = add['count']
    row['late_notes'] = '; '.join(add['notes'])
    return row


def shifts(day, branch_id):
    """Shifts the POS reported that opened or closed on `day`, opened first."""
    events = PosEvent.objects.select_related('device').filter(type__in=('shift.opened', 'shift.closed'))
    if branch_id:
        events = events.filter(device__branch_id=branch_id)
    ids = {str(e.payload.get('id')) for e in on_day(events, day) if e.payload.get('id')}
    if not ids:
        return []
    keys = [f'{kind}:{i}' for i in ids for kind in ('shift.opened', 'shift.closed')]
    found = {e.idempotency_key: e for e in events.filter(idempotency_key__in=keys)}
    rows = []
    for shift_id in ids:
        opened = found.get(f'shift.opened:{shift_id}')
        closed = found.get(f'shift.closed:{shift_id}')
        start = opened.payload if opened else {}
        end = closed.payload if closed else {}
        device = (opened or closed).device
        difference = money(end.get('difference')) if closed else None
        rows.append({
            'id': shift_id,
            'device': device.code,
            'cashier': who(start.get('cashier')) or who(end.get('openedBy'), 'Kasir'),
            'opened_at': clock(start.get('openedAt') or end.get('openedAt')),
            'opening_cash': money(start.get('openingCash', end.get('openingCash'))),
            'closed': closed is not None,
            'closed_at': clock(end.get('closedAt')),
            'closed_by': who(end.get('closedBy')),
            'sales_total': money(end.get('salesTotal')),
            'sales_count': int(end.get('salesCount') or 0),
            'cash_sales': money(end.get('cashSales')),
            'qris_sales': money(end.get('qrisSales')),
            'void_count': int(end.get('voidCount') or 0),
            'expected_cash': money(end.get('expectedCash')),
            'counted_cash': money(end.get('countedCash')),
            'difference': difference,
            'note': str(end.get('note') or '')[:120],
            'sort': str(start.get('openedAt') or end.get('openedAt') or ''),
        })
    late = late_sales([r['id'] for r in rows if r['closed']])
    for row in rows:
        add_late(row, late.get(row['id']))
    return sorted(rows, key=lambda r: r['sort'])


def menu(day, branch_id):
    sales = Sale.objects.filter(date=day, status='posted')
    rows, coverage, _ = collect_menu_sales(sales, branch_id)
    main = sorted((r for r in rows if r['kind'] == 'main'), key=lambda r: (-r['quantity'], r['name']))
    extra = sorted((r for r in rows if r['kind'] != 'main'), key=lambda r: (-r['quantity'], r['name']))
    for group in (main, extra):
        peak = max((r['quantity'] for r in group), default=0)
        for row in group:
            row['width'] = f'{(row["quantity"] / peak * 100) if peak else 0:.2f}'
            row['channels_text'] = ' · '.join(f'{name} {qty:g}' for name, qty in row['channel_breakdown'])
    return {
        'main': main, 'extra': extra,
        'main_qty': sum((r['quantity'] for r in main), Decimal(0)),
        'extra_qty': sum((r['quantity'] for r in extra), Decimal(0)),
        'missing': coverage['missing'],
    }


def cash_movements(day, branch_id):
    """Money the POS cash drawer took in or paid out besides sales (change float, buying gas)."""
    events = PosEvent.objects.filter(type='cash.movement')
    if branch_id:
        events = events.filter(device__branch_id=branch_id)
    rows = []
    for event in on_day(events, day).order_by('occurred_at', 'pk'):
        p = event.payload
        rows.append({
            'in': p.get('type') == 'in', 'amount': money(p.get('amount')), 'reason': str(p.get('reason') or '')[:60],
            'note': str(p.get('note') or '')[:80], 'by': who(p.get('user')), 'at': clock(p.get('occurredAt')),
        })
    return rows


def payout(day, branch_id):
    """The two figures the owner settles a day with: what reaches the bank account, and the cash."""
    result = sources(day)
    moves = cash_movements(day, branch_id)
    cash_in = sum((m['amount'] for m in moves if m['in']), ZERO)
    cash_out = sum((m['amount'] for m in moves if not m['in']), ZERO)
    day_shifts = shifts(day, branch_id)
    closed = [s for s in day_shifts if s['closed']]
    total = result['total']
    # the drawer starts the day with the first shift's float; a later shift takes over the same drawer,
    # so its opening cash is money already counted here and is not added again
    opening = day_shifts[0]['opening_cash'] if day_shifts else ZERO
    result.update(
        opening_cash=opening, cash_in=cash_in, cash_out=cash_out,
        cash_left=opening + result['cash'] + cash_in - cash_out, has_moves=bool(moves),
        shifts_closed=len(closed), shifts_open=len(day_shifts) - len(closed),
        difference=sum((s['difference'] for s in closed), ZERO),
        cash_share=result['cash'] / total * 100 if total else ZERO,
        bank_share=result['bank'] / total * 100 if total else ZERO,
    )
    return result


def pos_activity(day, branch_id):
    """Voids (any channel) with who and why, and the POS cash drawer's in/out."""
    voids = []
    for sale in Sale.objects.filter(date=day, status='void').order_by('pk'):
        event = sale.pos_events.filter(type='sale.voided').order_by('-received_at').first()
        payload = event.payload if event else {}
        reason = payload.get('reason') or re.sub(r'^POS:\s*', '', sale.void_reason or '')
        voids.append({
            'sale': sale, 'amount': sale.subtotal, 'reason': str(reason)[:120],
            'by': who(payload.get('voidedBy')), 'invoice': str(payload.get('invoiceNo') or '')[-4:],
            'at': clock(payload.get('voidedAt')),
        })
    cash = cash_movements(day, branch_id)
    return {
        'voids': voids, 'void_total': sum((v['amount'] for v in voids), ZERO),
        'cash': cash,
        'cash_in': sum((c['amount'] for c in cash if c['in']), ZERO),
        'cash_out': sum((c['amount'] for c in cash if not c['in']), ZERO),
    }


@login_required
def daily_report(request):
    day = pick_day(request.GET.get('day'))
    today = timezone.localdate()
    branch = getattr(request, 'branch', None)
    branch_id = branch.pk if branch else None
    return render(request, 'operations/daily_report.html', {
        'day': day,
        'day_value': day.isoformat(),
        'day_label': long_date(day),
        'is_today': day == today,
        'prev_day': (day - timedelta(days=1)).isoformat(),
        'next_day': (day + timedelta(days=1)).isoformat() if day < today else None,
        'money': sources(day),
        'shifts': shifts(day, branch_id),
        'menu': menu(day, branch_id),
        'activity': pos_activity(day, branch_id),
    })
