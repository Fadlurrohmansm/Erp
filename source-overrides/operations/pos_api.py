"""API for the Sayank POS phones (offline-first; they queue events and send them in order).

    GET  /api/pos/ping
    GET  /api/pos/catalog
    GET  /api/pos/employees   active employees of the branch, to link POS accounts
    GET  /api/pos/attendance-summary?employees=e1,e2   portal-style attendance totals per employee
    POST /api/pos/events      header Idempotency-Key; repeats answer 409 = already recorded

Auth: ``Authorization: Bearer <device token>`` created in Pengaturan usaha (only a hash is stored).
Reply codes follow the POS contract: 2xx/409 done, 4xx + message = rejected (the POS shows it and
the owner can fix data and resend), 5xx = POS retries later.
"""
import hashlib
import json
import re
import os
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from functools import wraps
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from tenancy.scope import current_branch

from .models import Channel, Expense, MenuCategory, POSProductAlias, PosDevice, PosEvent, Product, Sale
from .services import post_sale, void_sale

WIB = ZoneInfo('Asia/Jakarta')
EVENT_TYPES = {'sale.created', 'sale.voided', 'cash.movement', 'shift.opened', 'shift.closed',
               'attendance.checkin', 'attendance.checkout'}
# Kas keluar that is a real operating expense. Ingredient shopping stays a POS cash log, because stock
# purchases have their own flow in the ERP and posting both would double the cost.
EXPENSE_REASONS = {'beli gas': 'utilities'}
CROCKFORD = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'


# ---------- helpers ----------

def pos_app_url():
    """Where the Sayank POS web app lives, for links from the ERP and the employee portal."""
    return os.environ.get('ERP_POS_URL', 'https://seblaksayankpos.pages.dev').strip()


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_token():
    """Returns (token shown once to the owner, hash to store, last 4 characters as a hint)."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token), token[-4:]


def ulid_to_uuid(value):
    """POS ids are ULIDs (26 Crockford base32 chars = 128 bits); the ERP stores them as UUID tokens."""
    text = str(value or '').strip().upper()
    if len(text) != 26 or any(ch not in CROCKFORD for ch in text):
        raise ValidationError('ID transaksi POS tidak valid.')
    number = 0
    for ch in text:
        number = number * 32 + CROCKFORD.index(ch)
    return uuid.UUID(int=number)


def rupiah_int(value):
    try:
        number = Decimal(str(value))
    except Exception:
        raise ValidationError('Nominal tidak valid.')
    if number < 0 or number != number.to_integral_value():
        raise ValidationError('Nominal harus rupiah bulat dan tidak negatif.')
    return number


def local_date(iso):
    try:
        moment = datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
    except ValueError:
        raise ValidationError('Waktu transaksi tidak valid.')
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=WIB)
    return moment.astimezone(WIB).date(), moment


def cors(response):
    allowed = [o.strip() for o in os.environ.get('ERP_POS_ORIGINS', '').split(',') if o.strip()]
    response['Access-Control-Allow-Origin'] = allowed[0] if len(allowed) == 1 else '*'
    response['Access-Control-Allow-Headers'] = 'Authorization, Content-Type, Idempotency-Key, X-Device-Code, Accept'
    response['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    response['Access-Control-Max-Age'] = '86400'
    response['Vary'] = 'Origin'
    return response


def reply(status=200, **body):
    return cors(JsonResponse(body, status=status, json_dumps_params={'ensure_ascii': False}))


def pos_endpoint(*methods):
    """CORS preflight, device auth, and the device's branch as the active branch scope."""
    def decorator(view):
        @csrf_exempt
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method == 'OPTIONS':
                return cors(HttpResponse(status=204))
            if request.method not in methods:
                return reply(405, ok=False, message='Metode tidak didukung.')
            given = request.headers.get('Authorization', '').removeprefix('Bearer ').strip()
            device = (PosDevice.objects.select_related('branch', 'created_by')
                      .filter(token_hash=hash_token(given), active=True).first()) if len(given) >= 24 else None
            if device is None:
                return reply(401, ok=False, message='Token perangkat tidak valid atau sudah dinonaktifkan.')
            now = timezone.now()
            if device.last_seen_at is None or now - device.last_seen_at > timedelta(minutes=1):
                PosDevice.objects.filter(pk=device.pk).update(last_seen_at=now)
            token = current_branch.set(device.branch_id)
            try:
                return view(request, device, *args, **kwargs)
            finally:
                current_branch.reset(token)
        return wrapped
    return decorator


# ---------- ping & catalog ----------

@pos_endpoint('GET')
def ping(request, device):
    from core.attendance_notifications import push_configured
    from django.conf import settings as conf
    return reply(ok=True, branch=device.branch.name, device=device.code, serverTime=timezone.localtime().isoformat(),
                 pushKey=conf.ERP_PUSH_PUBLIC_KEY if push_configured() else '')


@pos_endpoint('POST')
def push_subscription(request, device):
    """The POS phone turns the "absen & mulai shift" reminder on ({endpoint, keys}) or off ({endpoint, remove})."""
    from core.attendance_notifications import push_configured, valid_endpoint, valid_key
    from .models import PosPushSubscription
    if len(request.body) > 4096:
        return reply(400, ok=False, message='Data perangkat terlalu besar.')
    try:
        data = json.loads(request.body)
    except ValueError:
        return reply(400, ok=False, message='Data perangkat tidak valid.')
    if not isinstance(data, dict) or not valid_endpoint(data.get('endpoint')):
        return reply(400, ok=False, message='Layanan notifikasi browser ini belum didukung.')
    endpoint = data['endpoint']
    if data.get('remove') is True:
        PosPushSubscription.objects.filter(device=device, endpoint=endpoint).delete()
        return reply(ok=True, subscribed=False)
    keys = data.get('keys')
    if not isinstance(keys, dict) or not valid_key(keys.get('p256dh'), 65, b'') or not valid_key(keys.get('auth'), 16):
        return reply(400, ok=False, message='Kunci notifikasi browser tidak valid.')
    if not push_configured():
        return reply(503, ok=False, message='Notifikasi HP belum tersedia di ERP.')
    with transaction.atomic():
        PosDevice.objects.select_for_update().filter(pk=device.pk).first()
        if PosPushSubscription.objects.filter(device=device).exclude(endpoint=endpoint).count() >= 3:
            PosPushSubscription.objects.filter(device=device).exclude(endpoint=endpoint).order_by('created_at').first().delete()
        PosPushSubscription.objects.update_or_create(
            endpoint=endpoint, defaults={'device': device, 'p256dh': keys['p256dh'], 'auth': keys['auth']})
    return reply(ok=True, subscribed=True)


@pos_endpoint('GET')
def catalog(request, device):
    """Active main menu of the device's branch. Add-ons (toppings) are not menu tiles on the POS."""
    products = list(Product.objects.filter(active=True).exclude(sales_kind='addon').select_related('category')
                    .order_by('category__name', 'name'))
    used = {p.category_id for p in products}
    categories = [{'id': f'c{c.pk}', 'name': c.name, 'sort': i, 'active': True}
                  for i, c in enumerate(MenuCategory.objects.filter(pk__in=used).order_by('name'))]
    if None in used:
        categories.append({'id': 'c0', 'name': 'Lainnya', 'sort': len(categories), 'active': True})
    return reply(
        serverTime=timezone.localtime().isoformat(),
        categories=categories,
        products=[{'id': f'p{p.pk}', 'categoryId': f'c{p.category_id or 0}', 'name': p.name,
                   'price': int(p.price), 'sort': i, 'active': True} for i, p in enumerate(products)],
    )


# ---------- employees (POS account linking + attendance) ----------

@pos_endpoint('GET')
def employees(request, device):
    """Active employees who may work at the device's branch. No pay data leaves the ERP."""
    from core.models import Employee
    from tenancy.models import PUNCTUALITY_WEEKDAY_FIELDS
    branch = device.branch
    rows = Employee.objects.filter(status='active').order_by('full_name')
    cutoffs = []
    for field in PUNCTUALITY_WEEKDAY_FIELDS:  # Monday … Sunday
        cutoff = getattr(branch, field) or branch.punctuality_cutoff
        cutoffs.append(cutoff.strftime('%H:%M') if cutoff else None)
    return reply(
        serverTime=timezone.localtime().isoformat(),
        branch=branch.name,
        punctualityCutoffs=cutoffs,
        employees=[{'id': f'e{e.pk}', 'code': e.employee_code, 'name': e.full_name, 'position': e.position,
                    'hireDate': e.hire_date.isoformat()} for e in rows],
    )


@pos_endpoint('GET')
def attendance_summary(request, device):
    """The employee portal's numbers for the POS dashboard: total present, total not present and tenure."""
    from django.db.models import Count, Q
    from core.models import Attendance, Employee
    ids = [x.strip() for x in request.GET.get('employees', '').split(',') if x.strip()][:50]
    pks = [int(x[1:]) for x in ids if x.startswith('e') and x[1:].isdigit()]
    today = timezone.localdate()
    items = []
    for employee in Employee.objects.filter(pk__in=pks).order_by('full_name'):  # branch-visible only
        totals = Attendance._base_manager.filter(
            employee_id=employee.pk, date__range=(employee.hire_date, today),
        ).aggregate(
            present=Count('pk', filter=Q(status__in=('present', 'late'))),
            not_present=Count('pk', filter=Q(status__in=('off', 'sick', 'leave'))),
            punctual=Count('pk', filter=Q(status='present', punctual=True)),
        )
        record = (Attendance._base_manager.filter(employee_id=employee.pk, date=today)
                  .select_related('portal_check_in').first())
        items.append({
            'id': f'e{employee.pk}',
            'name': employee.full_name,
            'position': employee.position,
            'active': employee.status == 'active',
            'hireDate': employee.hire_date.isoformat(),
            'tenure': employee.tenure,
            'present': totals['present'],
            'notPresent': totals['not_present'],
            'punctual': totals['punctual'],
            'today': None if record is None else {
                'status': record.status,
                'statusLabel': record.get_status_display(),
                'checkIn': record.check_in.strftime('%H:%M') if record.check_in else None,
                'checkOut': record.check_out.strftime('%H:%M') if record.check_out else None,
                'punctual': record.punctual,
                'source': check_in_source(record),
            },
        })
    return reply(serverTime=timezone.localtime().isoformat(), date=today.isoformat(), employees=items)


def find_employee(value, lock=False):
    from core.models import Employee
    text = str(value or '')
    if not (text.startswith('e') and text[1:].isdigit()):
        raise ValidationError('Akun POS ini belum terhubung ke karyawan ERP.')
    # visibility follows the device branch (own employees + shared ones)
    if not Employee.objects.filter(pk=int(text[1:])).exists():
        raise ValidationError('Karyawan tidak ditemukan di cabang ini. Hubungkan ulang akun POS-nya.')
    manager = Employee._base_manager.select_for_update() if lock else Employee._base_manager
    return manager.get(pk=int(text[1:]))


def handle_attendance_checkin(device, payload):
    """Same rules as the employee portal check-in, with the POS device as the place of work."""
    from core.attendance_rules import is_punctual
    from core.models import Attendance
    day, moment = local_date(payload.get('checkInAt'))
    at = moment.astimezone(WIB).time().replace(microsecond=0)
    # the owner attendance editor and the portal take the same employee row lock
    employee = find_employee(payload.get('employeeId'), lock=True)
    if employee.status != 'active' or employee.hire_date > day:
        raise ValidationError(f'Absensi {employee.full_name} belum tersedia (karyawan tidak aktif atau belum mulai kerja).')
    record = Attendance._base_manager.filter(employee_id=employee.pk, date=day).first()
    if record and (record.check_in or hasattr(record, 'portal_check_in')):
        # the portal (or the owner) got there first: that check-in stays, the POS one is not used
        source = check_in_source(record)
        where = {'portal': ' di portal karyawan', 'pos': ' di POS'}.get(source, '')
        return {}, (f'Jam masuk {employee.full_name} sudah tercatat{where} ({record.check_in:%H:%M})'
                    if record.check_in else f'Jam masuk {employee.full_name} sudah tercatat{where}')
    if record and record.status not in ('present', 'late'):
        raise ValidationError(f'Status absensi {employee.full_name} hari ini sudah "{record.get_status_display()}". '
                              'Owner perlu mengoreksinya di ERP.')
    if record and record.check_out and at >= record.check_out:
        raise ValidationError('Jam pulang sudah tercatat lebih awal. Owner perlu mengoreksi jam masuk di ERP.')
    previous_punctual = record.punctual if record else None
    if record is None:
        record = Attendance(employee=employee, branch_id=employee.branch_id, work_branch_id=device.branch_id,
                            date=day, status='present', notes=f'Absen POS {device.code}'[:255])
    record.check_in = at
    branch = record.work_branch if record.work_branch_id else employee.branch
    cutoff = branch.punctuality_cutoff_for(day)
    record.punctual = cutoff is not None and record.status == 'present' and is_punctual(at, cutoff)
    if record.pk:
        record.save(update_fields=('check_in', 'punctual'))
    else:
        record.save()
    # same evidence row as a portal check-in: time, location and device, shown to the owner + pushed
    from core.attendance_notifications import notify_attendance_owner
    from core.portal_models import EmployeeCheckIn
    location = pos_location(payload.get('location'))
    label = pos_device_label(device, payload.get('deviceLabel'))
    check_in = EmployeeCheckIn.objects.create(
        attendance=record, account=None, source='pos', recorded_at=moment, punctuality_cutoff=cutoff,
        previous_punctual=previous_punctual, device_label=label, **location,
    )
    name = employee.full_name
    transaction.on_commit(lambda: notify_attendance_owner(check_in.pk, label, name), robust=True)
    verdict = '' if cutoff is None else (' · tepat waktu' if record.punctual else ' · lewat batas hadir')
    return {}, f'Absen masuk {employee.full_name} {at:%H:%M}{verdict}{"" if location else " · tanpa lokasi"}'


def check_in_source(record):
    """Where today's check-in came from: portal, pos, or erp (typed by the owner)."""
    evidence = getattr(record, 'portal_check_in', None)
    return evidence.source if evidence is not None else 'erp'


def pos_location(value):
    """The phone's GPS fix, validated like the portal's; {} when missing or invalid (never blocks)."""
    from core.portal_forms import CheckInLocationForm
    if not isinstance(value, dict):
        return {}
    form = CheckInLocationForm({k: value.get(k) for k in ('latitude', 'longitude', 'accuracy')})
    return form.cleaned_data if form.is_valid() else {}


def pos_device_label(device, phone):
    """'POS SS1 · Samsung SM-A155F (Android) · Chrome': the registered POS device plus the phone."""
    phone = re.sub(r'[^A-Za-z0-9 ._+()·/-]', '', str(phone or ''))[:80].strip()
    return ' · '.join(x for x in (f'POS {device.code}', phone) if x)[:110]


def handle_attendance_checkout(device, payload):
    from core.models import Attendance
    day, _ = local_date(payload.get('checkInAt') or payload.get('checkOutAt'))
    _, moment = local_date(payload.get('checkOutAt'))
    at = moment.astimezone(WIB).time().replace(microsecond=0)
    employee = find_employee(payload.get('employeeId'), lock=True)
    record = Attendance._base_manager.filter(employee_id=employee.pk, date=day).first()
    if record is None or not record.check_in:
        raise ValidationError(f'Jam masuk {employee.full_name} tanggal {day:%d-%m-%Y} belum ada di ERP. '
                              'Kirim ulang absen masuknya dulu.')
    if moment.astimezone(WIB).date() != day or at <= record.check_in:
        # the ERP keeps one row per day and needs check-out after check-in on that same day
        return {}, f'Jam pulang {employee.full_name} lewat tengah malam, owner mengisinya di ERP'
    if record.check_out is None or at > record.check_out:
        record.check_out = at
        record.save(update_fields=('check_out',))
    return {}, f'Absen pulang {employee.full_name} {record.check_out:%H:%M}'


# ---------- events ----------

def find_product(product_id, name):
    text = str(product_id or '')
    if text.startswith('p') and text[1:].isdigit():
        product = Product.objects.filter(pk=int(text[1:])).first()
        if product:
            return product
    alias = POSProductAlias.objects.select_related('product').filter(name__iexact=name).first()
    if alias:
        return alias.product
    return Product.objects.filter(name__iexact=name, active=True).first()


def find_addon(name):
    """Topping / level surcharge → an ERP add-on product, matched by name or POS alias."""
    names = [name]
    level = name.split(' · ')[0].strip()
    if level != name:
        names += [level, f'Topping {level}']
    names.append(f'Topping {name}')
    for candidate in names:
        alias = POSProductAlias.objects.select_related('product').filter(name__iexact=candidate).first()
        if alias:
            return alias.product
        product = (Product.objects.filter(name__iexact=candidate, active=True)
                   .order_by(models_order_addon_first()).first())
        if product:
            return product
    return None


def models_order_addon_first():
    from django.db.models import Case, IntegerField, Value, When
    return Case(When(sales_kind='addon', then=Value(0)), default=Value(1), output_field=IntegerField())


def handle_sale_created(device, payload):
    day, _ = local_date(payload.get('createdAt'))
    channel = Channel.objects.filter(name__iexact='offline').first()
    if channel is None:
        raise ValidationError('Kanal Offline belum ada di cabang ini.')
    if Sale.objects.filter(date=day, channel=channel, is_recap=True, status='posted').exists():
        raise ValidationError(f'Tanggal {day:%d-%m-%Y} sudah punya rekap harian POS. Batalkan rekap itu dulu '
                              'supaya penjualan tidak terhitung dua kali.')
    lines = payload.get('lines') or []
    if not lines:
        raise ValidationError('Transaksi tanpa menu.')
    rows, folded, portions = [], [], 0
    for line in lines:
        qty = int(line.get('qty') or 0)
        name = str(line.get('productName') or '').strip()
        product = find_product(line.get('productId'), name)
        if product is None:
            raise ValidationError(f'Menu "{name}" belum ada di ERP cabang ini. Tambahkan menunya atau alias POS, '
                                  'lalu kirim ulang dari HP kasir.')
        unit_price = rupiah_int(line.get('unitPrice'))
        addons = []
        for mod in line.get('modifiers') or []:
            price = rupiah_int(mod.get('price') or 0)
            if not price:
                continue  # free extras (mie, sayur) have no price and are not posted
            mod_qty = int(mod.get('qty') or 1)
            addon = find_addon(str(mod.get('name') or ''))
            if addon is None:
                unit_price += price * mod_qty  # keep revenue right even without an add-on product
                folded.append(str(mod.get('name')))
            else:
                addons.append({'product': addon, 'quantity': mod_qty * qty, 'unit_price': price})
        rows.append({'product': product, 'quantity': qty, 'unit_price': unit_price})
        rows += addons
        if product.sales_kind == 'main':
            portions += qty
    total = rupiah_int(payload.get('total'))
    if sum(r['unit_price'] * r['quantity'] for r in rows) != total:
        raise ValidationError('Total transaksi tidak cocok dengan rincian menu.')
    payments = payload.get('payments') or []
    cash = sum(rupiah_int(p.get('amount')) for p in payments if p.get('method') == 'cash')
    qris = sum(rupiah_int(p.get('amount')) for p in payments if p.get('method') == 'qris')
    if cash + qris != total:
        raise ValidationError('Pembayaran tidak sama dengan total.')
    notes = f"POS {payload.get('invoiceNo', '')}"
    if payload.get('orderLabel'):
        notes += f" · {payload['orderLabel']}"
    if payload.get('enteredAt'):
        late_note = str(payload.get('lateNote') or '').strip()[:120]
        notes += ' · susulan' + (f': {late_note}' if late_note else '')
    if folded:
        notes += f" · tanpa produk tambahan ERP: {', '.join(sorted(set(folded)))}"
    sale = post_sale(header={'token': ulid_to_uuid(payload.get('id')), 'date': day, 'channel': channel,
                             'payment_method': 'qris' if qris and not cash else 'cash', 'notes': notes[:255]},
                     rows=rows, user=device.created_by)
    # reports split Offline cash vs QRIS and count portions from these fields
    Sale.objects.filter(pk=sale.pk).update(manual_cash=cash, manual_qris=qris, manual_portions=portions)
    return {'sale': sale}, f'Penjualan {sale.number}'


def handle_sale_voided(device, payload):
    sale = Sale.objects.filter(token=ulid_to_uuid(payload.get('id'))).first()
    if sale is None:
        raise ValidationError('Penjualan ini belum tercatat di ERP. Kirim ulang penjualannya dulu, lalu pembatalannya.')
    reason = str(payload.get('reason') or '').strip()
    void_sale(sale, user=device.created_by, reason=f'POS: {reason}'[:255])
    return {'sale': sale}, f'Pembatalan {sale.number}'


def handle_cash_movement(device, payload):
    reason = str(payload.get('reason') or '').strip()
    category = EXPENSE_REASONS.get(reason.casefold())
    if payload.get('type') != 'out' or category is None:
        return {}, 'Dicatat sebagai log kas POS'
    day, _ = local_date(payload.get('occurredAt'))
    note = str(payload.get('note') or '').strip()
    expense = Expense(token=ulid_to_uuid(payload.get('id')), date=day, category=category,
                      description=(f'POS {device.code}: {reason}' + (f' · {note}' if note else ''))[:200],
                      amount=rupiah_int(payload.get('amount')), created_by=device.created_by)
    expense.full_clean()
    expense.save()
    return {'expense': expense}, f'Biaya operasional {reason}'


def handle_log_only(device, payload):
    return {}, 'Dicatat sebagai log POS'


HANDLERS = {
    'sale.created': handle_sale_created,
    'sale.voided': handle_sale_voided,
    'cash.movement': handle_cash_movement,
    'shift.opened': handle_log_only,
    'shift.closed': handle_log_only,
    'attendance.checkin': handle_attendance_checkin,
    'attendance.checkout': handle_attendance_checkout,
}


def notify_owner(kind, payload, device, key, sale_pk=None):
    """Push shifts, sales and voids to the owner's phone once the event is stored."""
    from .pos_notifications import NOTIFIED, notify_pos_event
    if kind in NOTIFIED:
        code = device.code
        transaction.on_commit(lambda: notify_pos_event(kind, payload, code, key, sale_pk), robust=True)


@pos_endpoint('POST')
def events(request, device):
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return reply(400, ok=False, message='Body harus JSON.')
    kind = body.get('type')
    key = (request.headers.get('Idempotency-Key') or body.get('idempotencyKey') or '').strip()
    payload = body.get('payload') if isinstance(body.get('payload'), dict) else None
    if kind not in EVENT_TYPES or not key or payload is None:
        return reply(400, ok=False, message='Event POS tidak lengkap.')
    existing = PosEvent.objects.filter(idempotency_key=key).first()
    first_delivery = existing is None
    if existing and existing.status == 'done':
        return reply(409, ok=True, message='Sudah tercatat.', erpId=existing.sale_id or existing.expense_id)
    try:
        occurred = local_date(body['occurredAt'])[1] if body.get('occurredAt') else None
    except ValidationError:
        occurred = None
    try:
        with transaction.atomic():
            links, message = HANDLERS[kind](device, payload)
            event, _ = PosEvent.objects.update_or_create(
                idempotency_key=key,
                defaults={'device': device, 'type': kind, 'occurred_at': occurred, 'payload': payload,
                          'status': 'done', 'message': message, 'sale': links.get('sale'),
                          'expense': links.get('expense')},
            )
            if first_delivery:
                notify_owner(kind, payload, device, key, event.sale_id)
    except ValidationError as exc:
        text = '; '.join(exc.messages)[:255]
        PosEvent.objects.update_or_create(
            idempotency_key=key,
            defaults={'device': device, 'type': kind, 'occurred_at': occurred, 'payload': payload,
                      'status': 'rejected', 'message': text},
        )
        # the cashier really did it, even if the ERP could not book it yet: tell the owner once
        if first_delivery:
            notify_owner(kind, payload, device, key)
        return reply(422, ok=False, message=text)
    except (TypeError, ValueError, AttributeError):
        return reply(400, ok=False, message='Isi event POS tidak valid.')
    return reply(201, ok=True, message=message, erpId=event.sale_id or event.expense_id or event.pk)
