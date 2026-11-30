"""Analisis menu: insight dan geometri grafik untuk halaman Analisis menu.

Semua grafik digambar di server sebagai SVG/CSS agar ringan, bisa dibuka offline
(PWA), dan tidak bergantung pada pustaka JavaScript eksternal.
"""
from datetime import timedelta
from decimal import Decimal

ZERO = Decimal(0)
WEEKDAYS = ['Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab', 'Min']
# Urutan warna kanal tetap (tidak diputar). Kanal ke-7 dst digabung jadi "Lainnya".
CHANNEL_COLORS = ['#3f7d20', '#257de0', '#f47230', '#00a888', '#d28e05', '#6a4ce2']
OTHER_COLOR = '#9aa595'
QUADRANTS = {
    'star': {
        'label': 'Bintang', 'color': '#3f7d20',
        'hint': 'Laris dan untung besar. Pertahankan kualitas, tonjolkan di foto dan posisi teratas menu.',
    },
    'plowhorse': {
        'label': 'Kuda kerja', 'color': '#257de0',
        'hint': 'Laris tapi margin tipis. Coba naikkan harga sedikit, efisienkan resep/porsi, atau jual paket dengan add-on.',
    },
    'puzzle': {
        'label': 'Teka-teki', 'color': '#c98a00',
        'hint': 'Untung besar tapi jarang dipesan. Promosikan, perbaiki foto/nama, atau tawarkan sebagai rekomendasi.',
    },
    'dog': {
        'label': 'Perlu evaluasi', 'color': '#c2413a',
        'hint': 'Jarang dipesan dan margin tipis. Pertimbangkan ganti resep, gabungkan ke paket, atau hapus dari menu.',
    },
}


def _f(value):
    return float(value or 0)


def previous_period(start, end):
    days = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    return prev_end - timedelta(days=days - 1), prev_end


def pct_change(current, previous):
    if not previous:
        return None
    return round((_f(current) - _f(previous)) * 100 / _f(previous), 1)


def channel_palette(rows):
    totals = {}
    for row in rows:
        for channel, quantity in row['channels'].items():
            totals[channel] = totals.get(channel, ZERO) + quantity
    ordered = sorted(totals, key=lambda name: (-totals[name], name.casefold()))
    colors = {name: CHANNEL_COLORS[i] for i, name in enumerate(ordered[:len(CHANNEL_COLORS)])}
    return totals, colors


def channel_mix(totals, colors):
    grand = sum(totals.values(), ZERO)
    if not grand:
        return []
    mix, other = [], ZERO
    for name in sorted(totals, key=lambda n: (-totals[n], n.casefold())):
        if name in colors:
            mix.append({'name': name, 'quantity': totals[name], 'color': colors[name],
                        'share': round(_f(totals[name]) * 100 / _f(grand), 1)})
        else:
            other += totals[name]
    if other:
        mix.append({'name': 'Lainnya', 'quantity': other, 'color': OTHER_COLOR,
                    'share': round(_f(other) * 100 / _f(grand), 1)})
    return mix


def top_bars(rows, colors, limit=10):
    top = sorted(rows, key=lambda r: (-r['quantity'], r['name'].casefold()))[:limit]
    peak = _f(top[0]['quantity']) if top else 0
    bars = []
    for row in top:
        segments, other = [], ZERO
        for channel, quantity in sorted(row['channels'].items(), key=lambda kv: (-kv[1], kv[0])):
            if channel in colors:
                segments.append({'name': channel, 'quantity': quantity, 'color': colors[channel],
                                 'width': round(_f(quantity) * 100 / peak, 2) if peak else 0})
            else:
                other += quantity
        if other:
            segments.append({'name': 'Lainnya', 'quantity': other, 'color': OTHER_COLOR,
                             'width': round(_f(other) * 100 / peak, 2) if peak else 0})
        bars.append({'row': row, 'segments': segments})
    return bars


def pareto(rows):
    """Berapa menu yang menyumbang 80% unit."""
    total = sum((r['quantity'] for r in rows), ZERO)
    if not total:
        return None
    running, count = ZERO, 0
    for row in sorted(rows, key=lambda r: -r['quantity']):
        running += row['quantity']
        count += 1
        if running * 100 >= total * 80:
            break
    return {'count': count, 'menu_count': len(rows),
            'share': round(count * 100 / len(rows), 1)}


def daily_trend(daily, start, end, kind=''):
    """Kolom unit per hari (atau per minggu bila rentang > 62 hari)."""
    days = (end - start).days + 1
    weekly = days > 62
    buckets = []
    day = start
    while day <= end:
        label_day = day
        bucket_end = min(day + timedelta(days=6), end) if weekly else day
        units = ZERO
        cursor = day
        while cursor <= bucket_end:
            for item_kind, quantity in daily.get(cursor, {}).items():
                if not kind or item_kind == kind:
                    units += quantity
            cursor += timedelta(days=1)
        buckets.append({'start': label_day, 'end': bucket_end, 'units': units})
        day = bucket_end + timedelta(days=1)
    peak = max((_f(b['units']) for b in buckets), default=0)
    has_data = peak > 0
    width = 100 / len(buckets) if buckets else 100
    label_every = max(1, round(len(buckets) / 6))
    for i, bucket in enumerate(buckets):
        bucket['height'] = round(_f(bucket['units']) * 100 / peak, 2) if peak else 0
        bucket['x'] = round(i * width, 3)
        bucket['w'] = round(width, 3)
        bucket['show_label'] = i % label_every == 0
    nonzero = [b for b in buckets if b['units']]
    average = sum((b['units'] for b in nonzero), ZERO) / len(nonzero) if nonzero else ZERO
    best = max(nonzero, key=lambda b: b['units']) if nonzero else None
    return {
        'buckets': buckets, 'weekly': weekly, 'has_data': has_data, 'peak': peak,
        'average': average, 'best': best,
        'average_y': round(100 - _f(average) * 100 / peak, 2) if peak else 100,
    }


def weekday_profile(daily, start, end, kind=''):
    totals, counts = [ZERO] * 7, [0] * 7
    day = start
    while day <= end:
        counts[day.weekday()] += 1
        for item_kind, quantity in daily.get(day, {}).items():
            if not kind or item_kind == kind:
                totals[day.weekday()] += quantity
        day += timedelta(days=1)
    averages = [totals[i] / counts[i] if counts[i] else ZERO for i in range(7)]
    peak = max((_f(a) for a in averages), default=0)
    if not peak:
        return None
    best = max(range(7), key=lambda i: averages[i])
    return {
        'days': [{'label': WEEKDAYS[i], 'average': averages[i], 'is_best': i == best,
                  'height': round(_f(averages[i]) * 100 / peak, 2)} for i in range(7)],
        'best': WEEKDAYS[best], 'best_full': ['Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu', 'Minggu'][best],
    }


def attach_margin(rows, products):
    """Tambahkan harga rata-rata, HPP, dan margin kotor per unit bila menu cocok dengan data HPP."""
    by_name = {p.name.strip().casefold(): p for p in products}
    for row in rows:
        product = by_name.get(row['name'].casefold())
        row['product'] = product
        row['unit_price'] = row['unit_cost'] = row['unit_margin'] = row['margin_pct'] = None
        if not product:
            continue
        if row['priced_quantity']:
            price = row['amount'] / row['priced_quantity']
        else:
            price = Decimal(product.price or 0)
        if not price:
            continue
        cost_total, cost_units = ZERO, ZERO
        for channel, quantity in row['channels'].items():
            cost = product.cost_for_channel(channel)
            if cost:
                cost_total += Decimal(cost) * quantity
                cost_units += quantity
        if not cost_units:
            continue
        unit_cost = cost_total / cost_units
        row['unit_price'] = price
        row['unit_cost'] = unit_cost
        row['unit_margin'] = price - unit_cost
        row['margin_pct'] = round(_f(price - unit_cost) * 100 / _f(price), 1)
        row['margin_total'] = row['unit_margin'] * row['quantity']


def menu_engineering(rows):
    """Matriks menu engineering (popularitas vs margin kontribusi), metode Kasavana & Smith."""
    items = [r for r in rows if r.get('unit_margin') is not None and r['quantity'] > 0]
    if len(items) < 3:
        return None
    total_units = sum((r['quantity'] for r in items), ZERO)
    pop_threshold = total_units / len(items) * Decimal('0.7')
    margin_threshold = sum((r['unit_margin'] * r['quantity'] for r in items), ZERO) / total_units
    max_q = max(_f(r['quantity']) for r in items)
    margins = [_f(r['unit_margin']) for r in items]
    lo, hi = min(margins), max(margins)
    span = (hi - lo) or 1
    pad = span * 0.15
    lo, hi = lo - pad, hi + pad
    span = hi - lo

    def sx(q):  # skala akar agar menu kecil tidak menumpuk di kiri
        return round((_f(q) / max_q) ** 0.5 * 100, 2) if max_q else 0

    def sy(m):
        return round(100 - (_f(m) - lo) * 100 / span, 2)

    groups = {key: [] for key in QUADRANTS}
    points = []
    for row in sorted(items, key=lambda r: -r['quantity']):
        popular = row['quantity'] >= pop_threshold
        profitable = row['unit_margin'] >= margin_threshold
        key = ('star' if profitable else 'plowhorse') if popular else ('puzzle' if profitable else 'dog')
        row['quadrant'] = key
        row['quadrant_label'] = QUADRANTS[key]['label']
        groups[key].append(row)
        points.append({'row': row, 'x': sx(row['quantity']), 'y': sy(row['unit_margin']),
                       'color': QUADRANTS[key]['color']})
    # Label langsung hanya untuk beberapa titik teratas agar tidak bertumpuk.
    labelled = 0
    for point in points:
        if labelled < 6:
            point['label'] = True
            point['anchor'] = 'end' if point['x'] > 70 else 'start'
            labelled += 1
    # Koordinat SVG (viewBox 0 0 340 230, area plot x 44..330, y 12..196).
    def px(x):
        return round(44 + x * 2.86, 1)

    def py(y):
        return round(12 + y * 1.84, 1)
    for point in points:
        point['cx'], point['cy'] = px(point['x']), py(point['y'])
        point['lx'] = point['cx'] + (-8 if point.get('anchor') == 'end' else 8)
    ticks = []
    for i in range(5):
        value = lo + span * i / 4
        label = f"{value / 1000:.1f}rb".replace('.0rb', 'rb').replace('.', ',') if abs(value) >= 1000 else f"{value:.0f}"
        ticks.append({'label': label, 'cy': py(100 - i * 25)})
    return {
        'ticks': ticks,
        'pop_cx': px(sx(pop_threshold)), 'margin_cy': py(sy(margin_threshold)),
        'zero_cy': py(sy(0)) if lo < 0 < hi else None,
        'points': points,
        'pop_x': sx(pop_threshold), 'margin_y': sy(margin_threshold),
        'pop_threshold': pop_threshold, 'margin_threshold': margin_threshold,
        'zero_y': sy(0) if lo < 0 < hi else None,
        'groups': [{'key': key, **QUADRANTS[key], 'rows': groups[key]} for key in QUADRANTS],
        'count': len(items),
    }


def movers(rows, previous_rows, limit=5):
    prev = {(r['name'].casefold(), r['kind']): r['quantity'] for r in previous_rows}
    has_previous = bool(prev)
    changes = []
    for row in rows:
        before = prev.get((row['name'].casefold(), row['kind']), ZERO)
        row['previous_quantity'] = before
        row['change'] = row['quantity'] - before
        row['change_pct'] = pct_change(row['quantity'], before)
        row['is_new'] = has_previous and not before
        if max(row['quantity'], before) >= 5:
            changes.append(row)
    current = {(r['name'].casefold(), r['kind']) for r in rows}
    lost = sorted(
        ({'name': r['name'], 'kind_label': r['kind_label'], 'previous_quantity': r['quantity']}
         for r in previous_rows if (r['name'].casefold(), r['kind']) not in current and r['quantity'] >= 3),
        key=lambda r: -r['previous_quantity'],
    )
    rising = sorted((r for r in changes if r['change'] > 0), key=lambda r: -r['change'])[:limit]
    falling = sorted((r for r in changes if r['change'] < 0), key=lambda r: r['change'])[:limit]
    peak = max([_f(abs(r['change'])) for r in rising + falling] or [0])
    for r in rising + falling:
        r['change_width'] = round(_f(abs(r['change'])) * 100 / peak, 2) if peak else 0
    return {'rising': rising, 'falling': falling, 'lost': lost[:limit], 'has_previous': has_previous}


def unsold_products(rows, products, kind=''):
    sold = {r['name'].casefold() for r in rows}
    return [p for p in products
            if p.active and p.name.strip().casefold() not in sold and (not kind or p.sales_kind == kind)]


def build_insights(ctx):
    """Kalimat insight singkat yang bisa langsung ditindaklanjuti."""
    insights = []
    top = ctx['top_bars']
    if top:
        first = top[0]['row']
        insights.append({'tone': 'good', 'title': 'Menu paling laris',
                         'text': f"{first['name']} terjual {_fmt(first['quantity'])} unit "
                                 f"({first['share']}% dari semua unit tercatat)."})
    p = ctx['pareto']
    if p and p['menu_count'] >= 5:
        insights.append({'tone': 'info', 'title': 'Konsentrasi penjualan',
                         'text': f"{p['count']} dari {p['menu_count']} menu ({p['share']}%) menyumbang 80% unit. "
                                 + ('Fokuskan stok bahan dan kualitas pada menu ini.' if p['share'] <= 30
                                    else 'Penjualan cukup merata di banyak menu.')})
    m = ctx['movers']
    if m['rising']:
        r = m['rising'][0]
        insights.append({'tone': 'good', 'title': 'Naik paling pesat',
                         'text': f"{r['name']} naik {_fmt(r['change'])} unit dibanding periode sebelumnya"
                                 + (f" (+{r['change_pct']}%)." if r['change_pct'] is not None else ' (menu baru terjual).')})
    if m['falling']:
        r = m['falling'][0]
        insights.append({'tone': 'warn', 'title': 'Turun paling tajam',
                         'text': f"{r['name']} turun {_fmt(-r['change'])} unit ({r['change_pct']}%). "
                                 'Cek ketersediaan bahan, rating, atau harga di kanal online.'})
    mix = ctx['channel_mix']
    if len(mix) > 1:
        insights.append({'tone': 'info', 'title': 'Kanal dominan',
                         'text': f"{mix[0]['name']} menyumbang {mix[0]['share']}% unit terjual."})
    w = ctx['weekday']
    if w:
        insights.append({'tone': 'info', 'title': 'Hari tersibuk',
                         'text': f"Rata-rata unit tertinggi jatuh pada hari {w['best_full']}. "
                                 'Siapkan stok dan tenaga ekstra di hari itu.'})
    eng = ctx['engineering']
    if eng:
        groups = {g['key']: g['rows'] for g in eng['groups']}
        if groups['plowhorse']:
            names = ', '.join(r['name'] for r in groups['plowhorse'][:2])
            insights.append({'tone': 'warn', 'title': 'Laris tapi margin tipis',
                             'text': f"{names}: kandidat penyesuaian harga atau efisiensi resep."})
        if groups['puzzle']:
            names = ', '.join(r['name'] for r in groups['puzzle'][:2])
            insights.append({'tone': 'info', 'title': 'Potensi tersembunyi',
                             'text': f"{names} punya margin tinggi tapi jarang dipesan. Layak dipromosikan."})
    if ctx['unsold']:
        insights.append({'tone': 'warn', 'title': 'Menu aktif tanpa penjualan',
                         'text': f"{len(ctx['unsold'])} menu aktif tidak terjual pada periode ini. "
                                 'Evaluasi apakah masih perlu dipajang.'})
    return insights


def _fmt(value):
    return format(Decimal(value), 'f').rstrip('0').rstrip('.') if '.' in format(Decimal(value), 'f') else format(Decimal(value), 'f')
