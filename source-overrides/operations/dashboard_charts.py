"""Chart data for the dashboard: a weekly and a six-month bar chart, the month's trend line and today's team."""
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.db.models.functions import TruncMonth

MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des']
DAYS = ['Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab', 'Min']


def compact_rp(value):
    """Rp252 rb, Rp1,2 jt: short money labels for chart ticks and bar tags."""
    v = float(value or 0)
    sign = '-' if v < 0 else ''
    a = abs(v)
    if a >= 1_000_000_000:
        text = f'{a / 1e9:.1f}'.rstrip('0').rstrip('.') + ' M'
    elif a >= 1_000_000:
        text = f'{a / 1e6:.1f}'.rstrip('0').rstrip('.') + ' jt'
    elif a >= 1_000:
        text = f'{a / 1e3:.0f} rb'
    else:
        text = f'{a:.0f}'
    return f'{sign}Rp{text.replace(".", ",")}'


def nice_max(value):
    """Round a chart maximum up to 1, 2, 2.5 or 5 times a power of ten."""
    value = float(value or 0)
    if value <= 0:
        return 0
    power = 10 ** (len(str(int(value))) - 1)
    for step in (1, 2, 2.5, 5, 10):
        if value <= step * power:
            return step * power
    return 10 * power


def bar_chart(points, current_index):
    """points: [(label, title, value)]. Heights are percentages of a rounded maximum with four ticks."""
    top = nice_max(max((float(v) for _, _, v in points), default=0))
    bars = []
    for i, (label, title, value) in enumerate(points):
        v = float(value or 0)
        pct = round(v / top * 100, 1) if top and v > 0 else 0
        bars.append({
            'label': label, 'title': title, 'value': value, 'compact': compact_rp(value),
            'height': max(pct, 4) if v > 0 else 0, 'current': i == current_index,
        })
    ticks = [compact_rp(top * k / 4) for k in (4, 3, 2, 1)] + ['0'] if top else []
    return {'bars': bars, 'ticks': ticks, 'empty': not top}


def _smooth(points):
    """Catmull-Rom through the points, as SVG cubic curves."""
    if len(points) < 2:
        return ''
    d = [f'M{points[0][0]:.1f},{points[0][1]:.1f}']
    for i in range(len(points) - 1):
        p0 = points[i - 1] if i else points[i]
        p1, p2 = points[i], points[i + 1]
        p3 = points[i + 2] if i + 2 < len(points) else p2
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d.append(f'C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} {p2[0]:.1f},{p2[1]:.1f}')
    return ' '.join(d)


def area_chart(start, end, today, daily, selected, width=320, height=120):
    """Daily net revenue across the month as a smooth line with a soft fill."""
    last = min(end, today) if start <= today else end
    by_day = {row['date']: float(row['total'] or 0) for row in daily}
    days = [start + timedelta(days=i) for i in range((last - start).days + 1)] if last >= start else []
    values = [by_day.get(d, 0) for d in days]
    peak = max(values, default=0)
    if len(days) < 2 or peak <= 0:
        return {'empty': True}
    pad = 12
    pts = [
        (i / (len(days) - 1) * width, height - pad - (v / peak) * (height - pad * 2))
        for i, v in enumerate(values)
    ]
    line = _smooth(pts)
    focus = days.index(selected) if selected in days else len(days) - 1
    return {
        'empty': False, 'width': width, 'height': height, 'line': line,
        'fill': f'{line} L{width:.1f},{height} L0,{height} Z',
        'dot_x': round(pts[focus][0], 1), 'dot_y': round(pts[focus][1], 1),
        'dot_value': compact_rp(values[focus]), 'dot_date': days[focus],
        'first': days[0], 'last': days[-1],
    }


def dashboard_charts(sales, delivery_date, week_dates, start, end, today, daily, employees, present_ids):
    posted = sales.filter(status='posted')
    # this week, Monday to Sunday, the selected day highlighted
    week = list(week_dates)
    week_totals = {
        row['date']: row['total']
        for row in posted.filter(date__range=(week[0], week[-1])).values('date').annotate(total=Sum('net_revenue'))
    } if week else {}
    week_points = [
        (DAYS[d.weekday()], d.strftime('%d/%m'), week_totals.get(d, Decimal('0'))) for d in week
    ]
    week_chart = bar_chart(week_points, week.index(delivery_date) if delivery_date in week else -1)

    # six months ending at the selected month
    months = []
    y, m = start.year, start.month
    for _ in range(6):
        months.append(date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    months.reverse()
    month_totals = {
        (row['month'].date() if hasattr(row['month'], 'date') else row['month']): row['total']
        for row in posted.filter(date__gte=months[0], date__lte=end)
        .annotate(month=TruncMonth('date')).values('month').annotate(total=Sum('net_revenue'))
    }
    month_points = [
        (MONTHS[d.month - 1], f'{MONTHS[d.month - 1]} {d.year}', month_totals.get(d, Decimal('0'))) for d in months
    ]
    month_chart = bar_chart(month_points, len(months) - 1)

    people = [
        {'name': e.full_name, 'initial': (e.full_name or '?')[:1].upper(), 'present': e.pk in present_ids}
        for e in employees if getattr(e, 'status', 'active') == 'active'
    ]
    people.sort(key=lambda p: not p['present'])
    return {
        'week': week_chart,
        'months': month_chart,
        'area': area_chart(start, end, today, daily, delivery_date),
        'people': people[:4],
        'people_more': max(0, len(people) - 4),
        'people_total': len(people),
        'people_present': sum(p['present'] for p in people),
    }
