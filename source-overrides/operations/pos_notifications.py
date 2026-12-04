"""Owner phone notifications for what the cashier does in Sayank POS: shift opened/closed, sales, voids.

The POS sends these events to /api/pos/events within a second of them happening (when it is online and
paired). The owner enables notifications once per device on the ERP's Notifikasi page.
"""
import json
from datetime import datetime

from django.urls import reverse

NOTIFIED = {'shift.opened', 'shift.closed', 'sale.created', 'sale.voided'}


def rp(value):
    try:
        amount = int(round(float(value or 0)))
    except (TypeError, ValueError):
        amount = 0
    text = f'Rp{abs(amount):,}'.replace(',', '.')
    return f'-{text}' if amount < 0 else text


def clock(iso):
    try:
        return datetime.fromisoformat(str(iso)).strftime('%H.%M')
    except (TypeError, ValueError):
        return ''


def person(value, fallback='Kasir'):
    name = value.get('name') if isinstance(value, dict) else None
    return str(name).strip()[:40] if name else fallback


def count(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def menu_summary(lines):
    names = []
    for line in lines if isinstance(lines, list) else []:
        if not isinstance(line, dict):
            continue
        name = str(line.get('productName') or '').strip()[:30]
        qty = count(line.get('qty'))
        if name:
            names.append(f'{qty}× {name}' if qty > 1 else name)
    if len(names) > 3:
        return ', '.join(names[:3]) + f' +{len(names) - 3} lagi'
    return ', '.join(names)


def pay_method(payments):
    methods = {p.get('method') for p in payments if isinstance(p, dict)} if isinstance(payments, list) else set()
    if methods == {'cash', 'qris'}:
        return 'Tunai + QRIS'
    return 'QRIS' if methods == {'qris'} else 'Tunai'


def pos_notification(kind, payload, device_code, sale_pk=None):
    """Title, body and the ERP page to open, or None for events the owner is not notified about."""
    if kind not in NOTIFIED or not isinstance(payload, dict):
        return None
    where = f'POS {device_code}'
    if kind == 'shift.opened':
        at = clock(payload.get('openedAt'))
        title = f'{person(payload.get("cashier"))} membuka shift'
        body = ' · '.join(x for x in (where, f'{at} WIB' if at else '', f'modal {rp(payload.get("openingCash"))}') if x)
    elif kind == 'shift.closed':
        diff = count(payload.get('difference'))
        cash = 'kas pas' if diff == 0 else f'kas {"lebih" if diff > 0 else "kurang"} {rp(abs(diff))}'
        voids = count(payload.get('voidCount'))
        title = f'{person(payload.get("closedBy"))} menutup shift'
        body = ' · '.join(x for x in (
            f'Penjualan {rp(payload.get("salesTotal"))}', f'{count(payload.get("salesCount"))} transaksi',
            f'{voids} dibatalkan' if voids else '', cash, where,
        ) if x)
    elif kind == 'sale.created':
        title = f'Transaksi {rp(payload.get("total"))}'
        body = ' · '.join(x for x in (
            person(payload.get('cashier')), menu_summary(payload.get('lines')), pay_method(payload.get('payments')), where,
        ) if x)
    else:
        invoice = str(payload.get('invoiceNo') or '')[-4:]
        reason = str(payload.get('reason') or '').strip()[:80]
        title = f'Transaksi dibatalkan · {rp(payload.get("total"))}'
        body = ' · '.join(x for x in (
            person(payload.get('voidedBy')), f'No. {invoice}' if invoice else '', f'Alasan: {reason}' if reason else '', where,
        ) if x)
    path = reverse('sale_detail', args=[sale_pk]) if sale_pk and kind.startswith('sale.') else reverse('sale_list')
    return {'kind': 'pos', 'title': title[:90], 'body': body[:180], 'path': path}


def notify_pos_event(kind, payload, device_code, key, sale_pk=None):
    from core.attendance_notifications import send_owner_push
    message = pos_notification(kind, payload, device_code, sale_pk)
    if message is None:
        return
    # one tag per event: a retried delivery replaces, never stacks
    message['tag'] = 'pos-' + ''.join(c for c in key if c.isalnum() or c in '.:-')[:80]
    send_owner_push(json.dumps(message), ttl=6 * 3600)
