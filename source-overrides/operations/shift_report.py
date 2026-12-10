"""Riwayat shift: every cashier shift Sayank POS reported over a period, drawn so the owner can read it at a glance.

The POS sends `shift.opened` and `shift.closed` events that share the shift's id. Laporan harian shows one day of
them; this page pairs them over 7, 14 or 30 days (or a month) and adds a working-hours timeline, the cash
difference per shift, cash and QRIS sales per day, and a summary per cashier.
"""
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone

from .daily_report import DAYS, MONTHS, add_late, clock, late_sales, money, who
from .models import PosEvent

ZERO = Decimal(0)
TYPES = ('shift.opened', 'shift.closed')
RANGES = (7, 14, 30)
PRESETS = [('today', 'Hari ini'), ('yesterday', 'Kemarin')] + [(str(n), f'{n} hari') for n in RANGES]
MAX_DAYS = 92
OWNER_NAME = 'Owner Kasir'
OWNER_COLOR = '#4b5563'
COLORS = ('#1f8a4c', '#3d6fb4', '#b7791f', '#8e5bb5', '#d0605e', '#2a9d9a')
SHORT_DAYS = ['Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab', 'Min']
SHORT_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des']


def moment(value):
    """An ISO time from the POS as local time, or None."""
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_default_timezone())
    return timezone.localtime(parsed)


def short_date(day):
    return f'{SHORT_DAYS[day.weekday()]}, {day.day} {SHORT_MONTHS[day.month - 1]}'


def pct(value):
    """A percentage as a plain string for inline styles, whatever the locale."""
    return f'{max(0.0, min(100.0, float(value))):.2f}'


def parse_day(value):
    try:
        day = date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return day if 2000 <= day.year <= 2100 else None


def span_label(start, end):
    if start == end:
        return f'{start.day} {SHORT_MONTHS[start.month - 1]} {start.year}'
    head = f'{start.day} {SHORT_MONTHS[start.month - 1]}' + (f' {start.year}' if start.year != end.year else '')
    return f'{head} – {end.day} {SHORT_MONTHS[end.month - 1]} {end.year}'


def pick_period(params, today):
    """(start, end, key, label) from ?range=today|yesterday|7|14|30, ?start=&end= or ?month=YYYY-MM.

    14 days by default. A custom range is put in order, kept up to today and capped at MAX_DAYS.
    """
    first, last = parse_day(params.get('start')), parse_day(params.get('end'))
    if first or last:
        first, last = first or last, last or first
        first, last = sorted((min(first, today), min(last, today)))
        first = max(first, last - timedelta(days=MAX_DAYS - 1))
        return first, last, 'custom', 'Rentang tanggal'
    month = params.get('month', '')
    try:
        first = date.fromisoformat(f'{month}-01')
        if 2000 <= first.year <= 2100 and first <= today:
            last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            return first, min(last, today), 'month', f'{MONTHS[first.month - 1]} {first.year}'
    except ValueError:
        pass
    key = str(params.get('range', '14'))
    if key == 'today':
        return today, today, key, 'Hari ini'
    if key == 'yesterday':
        day = today - timedelta(days=1)
        return day, day, key, 'Kemarin'
    days = int(key) if key in {str(n) for n in RANGES} else 14
    return today - timedelta(days=days - 1), today, str(days), f'{days} hari terakhir'


def collect(start, end, branch_id):
    """Cashier shifts and "Owner Kasir" days between start and end, oldest first."""
    rows = shift_rows(start, end, branch_id) + owner_rows(start, end, branch_id)
    rows.sort(key=lambda r: (r['day'], r['began'] or datetime.min.replace(tzinfo=timezone.get_current_timezone())))
    return rows


def shift_rows(start, end, branch_id):
    """Shifts that opened (or, lacking an open event, closed) between start and end."""
    events = PosEvent.objects.select_related('device').filter(type__in=TYPES).exclude(status='rejected')
    if branch_id:
        events = events.filter(device__branch_id=branch_id)
    # A shift that opens late on `end` closes the next day, so look one day past the period for its pair.
    window = events.filter(Q(occurred_at__date__range=(start, end + timedelta(days=1)))
                           | Q(occurred_at__isnull=True, received_at__date__range=(start, end + timedelta(days=1))))
    ids = {str(e.payload.get('id')) for e in window if e.payload.get('id')}
    if not ids:
        return []
    keys = [f'{kind}:{i}' for i in ids for kind in TYPES]
    found = {e.idempotency_key: e for e in events.filter(idempotency_key__in=keys)}
    now = timezone.localtime()
    rows = []
    for shift_id in ids:
        opened = found.get(f'shift.opened:{shift_id}')
        closed = found.get(f'shift.closed:{shift_id}')
        if not (opened or closed):
            continue
        first = opened or closed
        start_payload = opened.payload if opened else {}
        end_payload = closed.payload if closed else {}
        began = moment(start_payload.get('openedAt') or end_payload.get('openedAt'))
        ended = moment(end_payload.get('closedAt')) if closed else None
        fallback = timezone.localtime(first.occurred_at or first.received_at)
        day = (began or fallback).date()
        if not start <= day <= end:
            continue
        rows.append({
            'id': shift_id,
            'kind': 'shift',
            'day': day,
            'day_label': short_date(day),
            'device': first.device.code,
            'cashier': who(start_payload.get('cashier')) or who(end_payload.get('openedBy'), 'Kasir'),
            'began': began,
            'ended': ended,
            'opened_at': clock(start_payload.get('openedAt') or end_payload.get('openedAt')),
            'closed_at': clock(end_payload.get('closedAt')),
            'closed_by': who(end_payload.get('closedBy')),
            'closed': closed is not None,
            'running': closed is None and day >= now.date() - timedelta(days=1),
            'opening_cash': money(start_payload.get('openingCash', end_payload.get('openingCash'))),
            'sales_total': money(end_payload.get('salesTotal')),
            'sales_count': int(end_payload.get('salesCount') or 0),
            'cash_sales': money(end_payload.get('cashSales')),
            'qris_sales': money(end_payload.get('qrisSales')),
            'void_count': int(end_payload.get('voidCount') or 0),
            'expected_cash': money(end_payload.get('expectedCash')),
            'counted_cash': money(end_payload.get('countedCash')),
            'difference': money(end_payload.get('difference')) if closed else None,
            'note': str(end_payload.get('note') or '')[:120],
        })
    late = late_sales([r['id'] for r in rows if r['closed']])
    for row in rows:
        add_late(row, late.get(row['id']))
    return rows


def owner_rows(start, end, branch_id):
    """The owner sells without a shift; each day's owner sales become one "Owner Kasir" row.

    Only owner sales outside a shift count here: an older owner sale made inside a cashier's shift is
    already part of that shift's totals. Voided sales are counted as voids, not as sales.
    """
    events = (PosEvent.objects.select_related('device', 'sale')
              .filter(type='sale.created', status='done', payload__cashier__role='owner')
              .filter(Q(occurred_at__date__range=(start, end + timedelta(days=1)))
                      | Q(occurred_at__isnull=True, received_at__date__range=(start, end + timedelta(days=1)))))
    if branch_id:
        events = events.filter(device__branch_id=branch_id)
    days = {}
    for event in events:
        payload = event.payload
        if payload.get('shiftId'):
            continue
        at = moment(payload.get('createdAt')) or timezone.localtime(event.occurred_at or event.received_at)
        if not start <= at.date() <= end:
            continue
        day = days.setdefault(at.date(), {'events': [], 'device': event.device.code})
        day['events'].append((at, event))
    rows = []
    for day, info in days.items():
        moments = [at for at, _ in info['events']]
        paid = [(at, e) for at, e in info['events'] if not (e.sale_id and e.sale and e.sale.status == 'void')]
        cash = qris = ZERO
        total = ZERO
        for _, event in paid:
            total += money(event.payload.get('total'))
            for payment in event.payload.get('payments') or []:
                if payment.get('method') == 'cash':
                    cash += money(payment.get('amount'))
                elif payment.get('method') == 'qris':
                    qris += money(payment.get('amount'))
        began, ended = min(moments), max(moments)
        rows.append({
            'id': f'owner-{day.isoformat()}',
            'kind': 'owner',
            'day': day,
            'day_label': short_date(day),
            'device': info['device'],
            'cashier': OWNER_NAME,
            'began': began,
            'ended': ended if ended > began else began + timedelta(minutes=15),
            'opened_at': began.strftime('%H.%M'),
            'closed_at': ended.strftime('%H.%M'),
            'closed_by': '',
            'closed': True,
            'running': False,
            'opening_cash': ZERO,
            'sales_total': total,
            'sales_count': len(paid),
            'cash_sales': cash,
            'qris_sales': qris,
            'void_count': len(info['events']) - len(paid),
            'expected_cash': None,
            'counted_cash': None,
            'difference': None,
            'note': '',
            'moments': sorted(at for at, _ in paid),
        })
    return rows


def hours(row, now):
    """(start, end) of a shift in hours since midnight of its day; end may pass 24 for an overnight shift."""
    midnight = timezone.make_aware(datetime.combine(row['day'], time()), timezone.get_current_timezone())
    if row['began'] is None:
        return None
    begin = (row['began'] - midnight).total_seconds() / 3600
    if row['ended'] is not None:
        finish = (row['ended'] - midnight).total_seconds() / 3600
    elif row['running']:
        finish = max(begin + .25, (now - midnight).total_seconds() / 3600)
    else:
        finish = None
    return begin, finish


def timeline(rows, days, now):
    """One lane per day with each shift placed on an hour axis that fits the period's earliest and latest hour."""
    spans = {id(r): hours(r, now) for r in rows}
    known = [s for s in spans.values() if s]
    for row in rows:
        if row['kind'] == 'owner':
            midnight = timezone.make_aware(datetime.combine(row['day'], time()), timezone.get_current_timezone())
            known += [((at - midnight).total_seconds() / 3600,) * 2 for at in row['moments']]
    low = min((int(s[0]) for s in known), default=8)
    high = max((min(24, int(-(-(s[1] if s[1] is not None else s[0] + 1) // 1))) for s in known), default=22)
    low, high = max(0, min(low, 8)), min(24, max(high, low + 6))
    width = high - low
    lanes = []
    for day in days:
        bars, owner = [], None
        for row in (r for r in rows if r['day'] == day):
            if row['kind'] == 'owner':
                # the owner has no shift span: one mark per sale, under the cashier shifts
                midnight = timezone.make_aware(datetime.combine(day, time()), timezone.get_current_timezone())
                marks = []
                for at in row['moments']:
                    hour = (at - midnight).total_seconds() / 3600
                    if low <= hour <= high:
                        marks.append({'left': pct((hour - low) / width * 100), 'time': at.strftime('%H.%M')})
                owner = {'row': row, 'marks': marks}
                continue
            span = spans[id(row)]
            if not span:
                continue
            begin, finish = span
            open_end = finish is None
            finish = high if finish is None else finish
            bars.append({
                'row': row,
                'left': pct((max(begin, low) - low) / width * 100),
                'width': pct(max(1.5, (min(finish, high) - max(begin, low)) / width * 100)),
                'overnight': finish > 24,
                'open_end': open_end,
                'length': f'{max(0, finish - begin):.1f}'.replace('.', ',') if not open_end else '',
            })
        lanes.append({'day': day, 'label': short_date(day), 'weekend': day.weekday() >= 5, 'bars': bars, 'owner': owner})
    ticks = [{'hour': h, 'left': pct((h - low) / width * 100), 'major': h % 2 == 0} for h in range(low, high + 1)]
    return {'lanes': lanes, 'ticks': ticks}


def difference_chart(rows):
    """Closed shifts in order, with bars that grow up for extra cash and down for missing cash."""
    closed = [r for r in rows if r['closed'] and r['difference'] is not None]
    peak = max((abs(r['difference']) for r in closed), default=ZERO)
    bars = []
    for row in closed:
        diff = row['difference']
        tone = 'pas' if diff == 0 else ('lebih' if diff > 0 else 'kurang')
        bars.append({'row': row, 'tone': tone, 'size': pct(abs(diff) / peak * 100 if peak else 0)})
    return {'bars': bars, 'peak': peak}


def sales_by_day(rows, days):
    """Cash and QRIS from closed shifts per day, as stacked bar heights."""
    totals = {day: {'cash': ZERO, 'qris': ZERO, 'count': 0} for day in days}
    for row in rows:
        if row['closed'] and row['day'] in totals:
            totals[row['day']]['cash'] += row['cash_sales']
            totals[row['day']]['qris'] += row['qris_sales']
            totals[row['day']]['count'] += row['sales_count']
    peak = max((t['cash'] + t['qris'] for t in totals.values()), default=ZERO)
    bars = []
    for day, t in totals.items():
        total = t['cash'] + t['qris']
        bars.append({
            'day': day, 'label': f'{day.day}', 'title': short_date(day), 'cash': t['cash'], 'qris': t['qris'],
            'total': total, 'count': t['count'],
            'cash_size': pct(t['cash'] / peak * 100 if peak else 0),
            'qris_size': pct(t['qris'] / peak * 100 if peak else 0),
        })
    tick = max(1, len(bars) // 10)
    for i, bar in enumerate(bars):
        bar['tick'] = i % tick == 0 or i == len(bars) - 1
    return {'bars': bars, 'peak': peak,
            'cash': sum((b['cash'] for b in bars), ZERO), 'qris': sum((b['qris'] for b in bars), ZERO)}


def sales_by_shift(rows):
    """For a single day: cash and QRIS of each closed shift, in the order they opened."""
    closed = [r for r in rows if r['closed']]
    peak = max((r['cash_sales'] + r['qris_sales'] for r in closed), default=ZERO)
    bars = [{
        'row': row, 'label': row['opened_at'] or '–', 'title': f'{row["cashier"]} · {row["opened_at"]}–{row["closed_at"]}',
        'cash': row['cash_sales'], 'qris': row['qris_sales'], 'count': row['sales_count'], 'tick': True,
        'cash_size': pct(row['cash_sales'] / peak * 100 if peak else 0),
        'qris_size': pct(row['qris_sales'] / peak * 100 if peak else 0),
    } for row in closed]
    return {'bars': bars, 'peak': peak, 'per_shift': True,
            'cash': sum((r['cash_sales'] for r in closed), ZERO), 'qris': sum((r['qris_sales'] for r in closed), ZERO)}


def per_cashier(rows, colors):
    people = {}
    for row in rows:
        p = people.setdefault(row['cashier'], {
            'name': row['cashier'], 'color': colors[row['cashier']], 'shifts': 0, 'closed': 0, 'pas': 0,
            'sales': ZERO, 'count': 0, 'short': ZERO, 'over': ZERO, 'hours': 0.0, 'counted': 0, 'cash': ZERO,
            'owner': row['kind'] == 'owner',
        })
        p['shifts'] += 1
        if row['closed']:
            p['closed'] += 1
            p['sales'] += row['sales_total']
            p['count'] += row['sales_count']
            p['cash'] += row['cash_sales']
            if row['difference'] is not None:
                p['counted'] += 1
                p['pas'] += row['difference'] == 0
                p['short'] += min(row['difference'], ZERO)
                p['over'] += max(row['difference'], ZERO)
                if row['began'] and row['ended']:
                    p['hours'] += (row['ended'] - row['began']).total_seconds() / 3600
    result = sorted(people.values(), key=lambda p: (-p['sales'], p['name']))
    for p in result:
        p['accuracy'] = round(p['pas'] / p['counted'] * 100) if p['counted'] else None
        p['ring'] = pct(p['accuracy'] or 0)
        p['average'] = (p['sales'] / p['closed']).quantize(Decimal(1)) if p['closed'] else ZERO
        p['hours_label'] = f'{p["hours"]:.0f}'
        p['initial'] = (p['name'][:1] or '?').upper()
    return result


def combined(rows):
    """Cash and QRIS from the cashiers' shifts plus the owner's own sales, for the period and per day.

    Shift money is what the cashier's drawer took (cash) and what came in by QRIS during closed shifts;
    owner money is the owner's sales outside any shift. Each owner row gets that day's totals too.
    """
    shifts = [r for r in rows if r['kind'] == 'shift' and r['closed']]
    owners = [r for r in rows if r['kind'] == 'owner']

    def totals(shift_rows, owner_rows):
        cash = {'shift': sum((r['cash_sales'] for r in shift_rows), ZERO),
                'owner': sum((r['cash_sales'] for r in owner_rows), ZERO)}
        qris = {'shift': sum((r['qris_sales'] for r in shift_rows), ZERO),
                'owner': sum((r['qris_sales'] for r in owner_rows), ZERO)}
        cash['total'] = cash['shift'] + cash['owner']
        qris['total'] = qris['shift'] + qris['owner']
        return {'cash': cash, 'qris': qris, 'total': cash['total'] + qris['total']}

    for owner in owners:
        owner['combined'] = totals([r for r in shifts if r['day'] == owner['day']], [owner])
    return totals(shifts, owners) if owners else None


def summarize(rows):
    closed = [r for r in rows if r['closed']]
    counted = [r for r in closed if r['difference'] is not None]
    pas = sum(1 for r in counted if r['difference'] == 0)
    worked = [(r['ended'] - r['began']).total_seconds() / 3600 for r in counted if r['began'] and r['ended']]
    return {
        'shifts': len(rows), 'closed': len(closed), 'running': sum(1 for r in rows if r['running']),
        'unclosed': sum(1 for r in rows if not r['closed'] and not r['running']),
        'sales': sum((r['sales_total'] for r in closed), ZERO),
        'count': sum(r['sales_count'] for r in closed),
        'voids': sum(r['void_count'] for r in closed),
        'difference': sum((r['difference'] for r in counted), ZERO),
        'short': sum((r['difference'] for r in counted if r['difference'] < 0), ZERO),
        'over': sum((r['difference'] for r in counted if r['difference'] > 0), ZERO),
        'pas': pas,
        'counted': len(counted),
        'accuracy': round(pas / len(counted) * 100) if counted else None,
        'ring': pct(pas / len(counted) * 100 if counted else 0),
        'owner_days': sum(1 for r in rows if r['kind'] == 'owner'),
        'average_hours': f'{sum(worked) / len(worked):.1f}'.replace('.', ',') if worked else None,
    }


@login_required
def shift_history(request):
    today = timezone.localdate()
    start, end, key, label = pick_period(request.GET, today)
    branch = getattr(request, 'branch', None)
    rows = collect(start, end, branch.pk if branch else None)
    names = sorted({r['cashier'] for r in rows if r['kind'] == 'shift'})
    colors = {name: COLORS[i % len(COLORS)] for i, name in enumerate(names)}
    if any(r['kind'] == 'owner' for r in rows):
        names.append(OWNER_NAME)
        colors[OWNER_NAME] = OWNER_COLOR
    cashier = request.GET.get('cashier', '')
    if cashier in colors:
        rows = [r for r in rows if r['cashier'] == cashier]
    else:
        cashier = ''
    for row in rows:
        row['color'] = colors[row['cashier']]
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    now = timezone.localtime()
    return render(request, 'operations/shift_history.html', {
        'period': {'start': start, 'end': end, 'key': key, 'label': label, 'range_label': span_label(start, end),
                   'single': start == end},
        'presets': PRESETS,
        'start_value': start.isoformat(),
        'end_value': end.isoformat(),
        'cashiers': [{'name': n, 'color': colors[n]} for n in names],
        'cashier': cashier,
        'summary': summarize(rows),
        'combined': combined(rows),
        'timeline': timeline(rows, days, now),
        'differences': difference_chart(rows),
        'sales': sales_by_shift(rows) if start == end else sales_by_day(rows, days),
        'people': per_cashier(rows, colors),
        'shifts': list(reversed(rows)),
        'today': today,
        'day_names': DAYS,
    })
