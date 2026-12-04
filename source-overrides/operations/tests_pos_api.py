import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from tenancy.models import Branch
from tenancy.scope import current_branch

from .models import Channel, Expense, MenuCategory, POSProductAlias, PosDevice, PosEvent, Product, Sale
from .pos_api import hash_token, new_token, ulid_to_uuid

SALE_ID = '01JEXABCDEFGHJKMNPQRSTVWXY'
CASH_ID = '01JEXABCDEFGHJKMNPQRSTVWX0'


class PosApiBase(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('owner', 'o@example.com', 'testing')
        self.branch = Branch.objects.get()
        self.branch.name = 'Sigura-gura'
        self.branch.save()
        self.ctx = current_branch.set(self.branch.pk)
        self.offline, _ = Channel.objects.get_or_create(name='Offline')
        self.paket = MenuCategory.objects.create(name='Paket Seblak')
        self.cinta = Product.objects.create(name='Seblak Cinta', price=14000, category=self.paket)
        self.teh = Product.objects.create(name='Es Teh', price=5000)
        self.telor = Product.objects.create(name='Telor', price=3000, sales_kind='addon')
        self.level = Product.objects.create(name='Level 4', price=2000, sales_kind='addon')
        self.token, digest, hint = new_token()
        self.device = PosDevice.objects.create(branch=self.branch, code='SS1', token_hash=digest, token_hint=hint,
                                               created_by=self.owner)
        today = timezone.localdate()
        self.when = f'{today.isoformat()}T20:20:26+07:00'

    def tearDown(self):
        current_branch.reset(self.ctx)

    def auth(self, token=None):
        return {'HTTP_AUTHORIZATION': f'Bearer {token or self.token}'}

    def post_event(self, kind, payload, key=None, token=None):
        return self.client.post(
            reverse('api_pos_events'),
            data=json.dumps({'deviceCode': 'SS1', 'type': kind, 'occurredAt': self.when, 'payload': payload}),
            content_type='application/json',
            HTTP_IDEMPOTENCY_KEY=key or f'{kind}:{payload.get("id")}',
            **self.auth(token),
        )

    def sale_payload(self, **over):
        payload = {
            'id': SALE_ID, 'invoiceNo': 'SS1-261202-0042', 'createdAt': self.when, 'orderType': 'dine_in',
            'orderLabel': 'Budi',
            'lines': [{
                'productId': 'seblak-cinta', 'productName': 'Seblak Cinta', 'unitPrice': 14000, 'qty': 2,
                'note': 'Kuah dikit', 'lineTotal': 38000,
                'modifiers': [
                    {'group': 'Level Pedas', 'optionId': 'lvl-4', 'name': 'Level 4 · Sangat pedas', 'price': 2000, 'qty': 1},
                    {'group': 'Extra Gratis', 'optionId': 'x-mie', 'name': 'Mie', 'price': 0, 'qty': 1},
                    {'group': 'Topping', 'optionId': 't-telor', 'name': 'Telor', 'price': 3000, 'qty': 1},
                ],
            }],
            'subtotal': 38000, 'total': 38000,
            'payments': [{'method': 'cash', 'amount': 20000, 'tendered': 20000, 'change': 0},
                         {'method': 'qris', 'amount': 18000}],
        }
        payload.update(over)
        return payload


class PosApiTests(PosApiBase):
    def test_auth_cors_and_ping(self):
        self.assertEqual(self.client.get(reverse('api_pos_ping')).status_code, 401)
        self.assertEqual(self.client.get(reverse('api_pos_ping'), **self.auth('x' * 40)).status_code, 401)
        pre = self.client.options(reverse('api_pos_events'))
        self.assertEqual(pre.status_code, 204)
        self.assertIn('Idempotency-Key', pre['Access-Control-Allow-Headers'])
        res = self.client.get(reverse('api_pos_ping'), **self.auth())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['branch'], 'Sigura-gura')
        self.assertEqual(res['Access-Control-Allow-Origin'], '*')
        self.device.refresh_from_db()
        self.assertIsNotNone(self.device.last_seen_at)
        self.device.active = False
        self.device.save()
        self.assertEqual(self.client.get(reverse('api_pos_ping'), **self.auth()).status_code, 401)

    def test_catalog_lists_main_menu_only(self):
        body = self.client.get(reverse('api_pos_catalog'), **self.auth()).json()
        names = [p['name'] for p in body['products']]
        self.assertEqual(sorted(names), ['Es Teh', 'Seblak Cinta'])
        cinta = next(p for p in body['products'] if p['name'] == 'Seblak Cinta')
        self.assertEqual(cinta, {**cinta, 'id': f'p{self.cinta.pk}', 'categoryId': f'c{self.paket.pk}', 'price': 14000})
        self.assertIn({'id': 'c0', 'name': 'Lainnya', 'sort': 1, 'active': True}, body['categories'])

    def test_sale_posts_items_addons_payments_and_is_idempotent(self):
        res = self.post_event('sale.created', self.sale_payload())
        self.assertEqual(res.status_code, 201, res.content)
        sale = Sale.objects.get(token=ulid_to_uuid(SALE_ID))
        self.assertEqual(sale.channel_name, 'Offline')
        self.assertEqual(sale.subtotal, Decimal('38000'))
        self.assertEqual((sale.manual_cash, sale.manual_qris, sale.manual_portions), (Decimal('20000'), Decimal('18000'), 2))
        self.assertIn('SS1-261202-0042', sale.notes)
        items = sorted((i.product_name, i.quantity, int(i.unit_price)) for i in sale.items.all())
        self.assertEqual(items, [('Level 4', 2, 2000), ('Seblak Cinta', 2, 14000), ('Telor', 2, 3000)])
        again = self.post_event('sale.created', self.sale_payload())
        self.assertEqual(again.status_code, 409)
        self.assertEqual(Sale.objects.count(), 1)
        self.assertEqual(PosEvent.objects.get().status, 'done')

    def test_unknown_menu_is_rejected_then_accepted_after_an_alias(self):
        payload = self.sale_payload(lines=[{'productId': 'x', 'productName': 'Seblak Rindu', 'unitPrice': 12000,
                                            'qty': 1, 'modifiers': [], 'lineTotal': 12000}],
                                    total=12000, payments=[{'method': 'qris', 'amount': 12000}])
        res = self.post_event('sale.created', payload)
        self.assertEqual(res.status_code, 422)
        self.assertIn('Seblak Rindu', res.json()['message'])
        self.assertEqual(PosEvent.objects.get().status, 'rejected')
        POSProductAlias.objects.create(name='Seblak Rindu', product=self.cinta)
        res = self.post_event('sale.created', payload)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(PosEvent.objects.get().status, 'done')
        self.assertEqual(Sale.objects.get().payment_method, 'qris')

    def test_topping_without_addon_product_is_folded_into_the_price(self):
        self.telor.active = False
        self.telor.save()
        res = self.post_event('sale.created', self.sale_payload())
        self.assertEqual(res.status_code, 201, res.content)
        sale = Sale.objects.get()
        self.assertEqual(sale.subtotal, Decimal('38000'))
        self.assertIn('Telor', sale.notes)
        self.assertEqual(sale.items.get(product=self.cinta).unit_price, Decimal('17000'))

    def test_void_reverses_and_needs_the_sale_first(self):
        early = self.post_event('sale.voided', {'id': SALE_ID, 'invoiceNo': 'x', 'reason': 'Salah input'})
        self.assertEqual(early.status_code, 422)
        self.post_event('sale.created', self.sale_payload())
        res = self.post_event('sale.voided', {'id': SALE_ID, 'invoiceNo': 'x', 'reason': 'Salah input'})
        self.assertEqual(res.status_code, 201, res.content)
        sale = Sale.objects.get()
        self.assertEqual(sale.status, 'void')
        self.assertEqual(sale.void_reason, 'POS: Salah input')

    def test_cash_out_gas_becomes_an_expense_shopping_stays_a_log(self):
        gas = {'id': CASH_ID, 'type': 'out', 'amount': 25000, 'reason': 'Beli gas', 'note': '1 tabung',
               'occurredAt': self.when}
        self.assertEqual(self.post_event('cash.movement', gas).status_code, 201)
        expense = Expense.objects.get()
        self.assertEqual((expense.category, int(expense.amount)), ('utilities', 25000))
        shop = {**gas, 'id': SALE_ID, 'reason': 'Belanja bahan'}
        res = self.post_event('cash.movement', shop)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(Expense.objects.count(), 1)
        self.assertEqual(self.post_event('shift.closed', {'id': 's1'}, key='shift.closed:s1').status_code, 201)

    def test_day_with_a_recap_refuses_itemised_pos_sales(self):
        Sale.objects.create(date=timezone.localdate(), channel=self.offline, channel_name='Offline', is_recap=True,
                            subtotal=100000, net_revenue=100000, created_by=self.owner)
        res = self.post_event('sale.created', self.sale_payload())
        self.assertEqual(res.status_code, 422)
        self.assertIn('rekap harian', res.json()['message'])

    def test_owner_creates_a_device_token_shown_once(self):
        self.client.force_login(self.owner)
        res = self.client.post(reverse('pos_device_create'), {'code': 'ss2', 'name': 'HP 2'}, follow=True)
        token = res.context['pos_new_token']['token']
        device = PosDevice.objects.get(code='SS2')
        self.assertEqual(device.token_hash, hash_token(token))
        self.assertContains(res, token)
        settings_page = self.client.get(reverse('business_settings'))
        self.assertNotContains(settings_page, token)
        self.assertContains(settings_page, 'Buka Sayank POS')
        self.assertEqual(self.client.get(reverse('api_pos_ping'), **self.auth(token)).status_code, 200)


class PosAttendanceTests(PosApiBase):
    """Employee list for linking POS accounts, and check-in / check-out from the POS shift flow."""

    def setUp(self):
        super().setUp()
        from datetime import date, time
        from core.models import Employee
        self.branch.punctuality_cutoff = time(13, 0)
        self.branch.save()
        self.rahman = Employee.objects.create(employee_code='K1', full_name='Rahman', position='Kasir',
                                              hire_date=date(2026, 1, 1), base_salary=1500000)
        self.gone = Employee.objects.create(employee_code='K2', full_name='Lama', position='Kasir',
                                            hire_date=date(2026, 1, 1), status='inactive')
        self.today = timezone.localdate().isoformat()

    def checkin(self, at='12:58:10', employee=None, key='attendance.checkin:A1'):
        return self.post_event('attendance.checkin', {
            'id': 'A1', 'employeeId': f'e{self.rahman.pk}' if employee is None else employee, 'userName': 'Rahman',
            'checkInAt': f'{self.today}T{at}+07:00', 'location': {'latitude': -6.2, 'longitude': 106.8, 'accuracy': 12},
        }, key=key)

    def test_employee_list_has_active_staff_without_pay(self):
        res = self.client.get(reverse('api_pos_employees'), **self.auth())
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual([e['name'] for e in body['employees']], ['Rahman'])
        self.assertEqual(body['employees'][0]['id'], f'e{self.rahman.pk}')
        self.assertNotIn('base_salary', json.dumps(body))
        self.assertEqual(body['punctualityCutoffs'][0], '13:00')
        self.assertEqual(self.client.get(reverse('api_pos_employees')).status_code, 401)

    def test_checkin_creates_attendance_with_punctuality_and_is_idempotent(self):
        from core.models import Attendance
        res = self.checkin()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertIn('tepat waktu', res.json()['message'])
        record = Attendance._base_manager.get(employee=self.rahman)
        self.assertEqual((str(record.check_in), record.punctual, record.status), ('12:58:10', True, 'present'))
        self.assertEqual(record.work_branch_id, self.branch.pk)
        self.assertEqual(self.checkin().status_code, 409)
        # a second check-in the same day (other key) keeps the first time
        again = self.checkin(at='14:00:00', key='attendance.checkin:A2')
        self.assertEqual(again.status_code, 201)
        record.refresh_from_db()
        self.assertEqual(str(record.check_in), '12:58:10')

    def test_late_checkin_loses_the_bonus_and_checkout_sets_the_time(self):
        from core.models import Attendance
        self.checkin(at='13:20:00')
        out = self.post_event('attendance.checkout', {
            'id': 'A1', 'employeeId': f'e{self.rahman.pk}', 'checkInAt': f'{self.today}T13:20:00+07:00',
            'checkOutAt': f'{self.today}T22:45:00+07:00'}, key='attendance.checkout:A1')
        self.assertEqual(out.status_code, 201, out.content)
        record = Attendance._base_manager.get(employee=self.rahman)
        self.assertEqual((record.punctual, str(record.check_out)), (False, '22:45:00'))

    def test_checkin_refuses_unlinked_inactive_and_day_off(self):
        from core.models import Attendance
        self.assertEqual(self.checkin(employee='', key='k1').status_code, 422)
        self.assertEqual(self.checkin(employee=f'e{self.gone.pk}', key='k2').status_code, 422)
        Attendance.objects.create(employee=self.rahman, date=timezone.localdate(), status='off')
        res = self.checkin(key='k3')
        self.assertEqual(res.status_code, 422)
        self.assertIn('Libur', res.json()['message'])

    def test_attendance_summary_matches_the_employee_portal(self):
        from datetime import date, timedelta
        from core.models import Attendance
        today = timezone.localdate()
        Attendance.objects.create(employee=self.rahman, date=today - timedelta(days=2), status='present', punctual=True)
        Attendance.objects.create(employee=self.rahman, date=today - timedelta(days=1), status='sick')
        Attendance.objects.create(employee=self.rahman, date=date(2025, 12, 1), status='present')  # before hire
        self.checkin(at='13:10:00')
        res = self.client.get(reverse('api_pos_attendance_summary'),
                              {'employees': f'e{self.rahman.pk},e999999,x'}, **self.auth())
        self.assertEqual(res.status_code, 200)
        [row] = res.json()['employees']
        self.assertEqual((row['present'], row['notPresent'], row['punctual']), (2, 1, 1))
        self.assertEqual(row['today']['checkIn'], '13:10')
        self.assertFalse(row['today']['punctual'])
        self.assertEqual(row['tenure'], self.rahman.tenure)
        self.assertNotIn('salary', json.dumps(res.json()))
        self.assertEqual(self.client.get(reverse('api_pos_attendance_summary')).status_code, 401)


class PosCheckInEvidenceTests(PosAttendanceTests):
    """A POS check-in leaves the same evidence as a portal check-in (location, device) and notifies the owner."""

    def test_checkin_stores_location_device_and_notifies_the_owner(self):
        from unittest import mock
        from core.models import Attendance
        with mock.patch('core.attendance_notifications.notify_attendance_owner') as notify, \
                self.captureOnCommitCallbacks(execute=True):
            res = self.post_event('attendance.checkin', {
                'id': 'A1', 'employeeId': f'e{self.rahman.pk}', 'checkInAt': f'{self.today}T12:58:10+07:00',
                'location': {'latitude': -6.2, 'longitude': 106.8, 'accuracy': 12},
                'deviceLabel': 'SM-A155F (Android) · Chrome<script>',
            }, key='attendance.checkin:E1')
        self.assertEqual(res.status_code, 201, res.content)
        log = Attendance._base_manager.get(employee=self.rahman).portal_check_in
        self.assertEqual((log.source, log.account_id), ('pos', None))
        self.assertEqual((float(log.latitude), float(log.longitude), float(log.accuracy)), (-6.2, 106.8, 12.0))
        self.assertEqual(log.device_label, f'POS {self.device.code} · SM-A155F (Android) · Chromescript')
        notify.assert_called_once_with(log.pk, log.device_label, 'Rahman')
        summary = self.client.get(reverse('api_pos_attendance_summary'),
                                  {'employees': f'e{self.rahman.pk}'}, **self.auth()).json()
        self.assertEqual(summary['employees'][0]['today']['source'], 'pos')

    def test_checkin_without_location_is_kept_and_location_page_explains(self):
        from core.models import Attendance
        res = self.post_event('attendance.checkin', {
            'id': 'A1', 'employeeId': f'e{self.rahman.pk}', 'checkInAt': f'{self.today}T12:58:10+07:00',
            'location': None,
        }, key='attendance.checkin:E2')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertIn('tanpa lokasi', res.json()['message'])
        log = Attendance._base_manager.get(employee=self.rahman).portal_check_in
        self.assertFalse(log.has_location)
        self.client.force_login(self.owner)
        page = self.client.get(reverse('attendance_notification_location', args=[log.pk]))
        self.assertEqual(page.status_code, 302)
        self.assertIn('/attendance/', page['Location'])
        listing = self.client.get(reverse('attendance_notifications'))
        self.assertContains(listing, 'Tidak tercatat')

    def test_portal_checkin_wins_over_a_later_pos_checkin(self):
        from datetime import datetime, time
        from core.models import Attendance
        from core.portal_models import EmployeeCheckIn
        record = Attendance.objects.create(employee=self.rahman, date=timezone.localdate(), status='present',
                                           check_in=time(12, 40), punctual=True)
        EmployeeCheckIn.objects.create(attendance=record, account=None, source='portal',
                                       recorded_at=timezone.now(), latitude=1, longitude=1, accuracy=5)
        res = self.checkin(at='12:58:10', key='attendance.checkin:E3')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertIn('di portal karyawan (12:40)', res.json()['message'])
        record.refresh_from_db()
        self.assertEqual(str(record.check_in), '12:40:00')
        self.assertEqual(EmployeeCheckIn.objects.count(), 1)
        summary = self.client.get(reverse('api_pos_attendance_summary'),
                                  {'employees': f'e{self.rahman.pk}'}, **self.auth()).json()
        self.assertEqual(summary['employees'][0]['today']['source'], 'portal')


class PosOwnerNotificationTests(PosApiBase):
    """Shifts, sales and voids reach the owner's phone once per event, never on a retry."""

    def sent(self):
        from unittest import mock
        return mock.patch('core.attendance_notifications.send_owner_push')

    def test_shift_open_and_close_notify_the_owner(self):
        with self.sent() as push, self.captureOnCommitCallbacks(execute=True):
            self.post_event('shift.opened', {'id': 'S1', 'openedAt': f'{self.when[:10]}T08:02:00+07:00',
                                             'openingCash': 200000, 'cashier': {'id': 'u1', 'name': 'Rahman'}})
            self.post_event('shift.closed', {'id': 'S1', 'closedBy': {'id': 'u1', 'name': 'Rahman'},
                                             'salesTotal': 1250000, 'salesCount': 34, 'voidCount': 1,
                                             'difference': -2000})
        opened, closed = (json.loads(c.args[0]) for c in push.call_args_list)
        self.assertEqual(opened['title'], 'Rahman membuka shift')
        self.assertEqual(opened['body'], 'POS SS1 · 08.02 WIB · modal Rp200.000')
        self.assertEqual(closed['title'], 'Rahman menutup shift')
        self.assertEqual(closed['body'], 'Penjualan Rp1.250.000 · 34 transaksi · 1 dibatalkan · kas kurang Rp2.000 · POS SS1')
        self.assertEqual((opened['kind'], opened['path']), ('pos', reverse('sale_list')))

    def test_sale_notifies_once_and_opens_the_erp_sale(self):
        payload = self.sale_payload(cashier={'id': 'u1', 'name': 'Rahman', 'role': 'cashier'})
        with self.sent() as push, self.captureOnCommitCallbacks(execute=True):
            self.post_event('sale.created', payload)
            self.post_event('sale.created', payload)  # retry: already recorded
        push.assert_called_once()
        message = json.loads(push.call_args.args[0])
        sale = Sale.objects.get()
        self.assertEqual(message['title'], 'Transaksi Rp38.000')
        self.assertEqual(message['body'], 'Rahman · 2× Seblak Cinta · Tunai + QRIS · POS SS1')
        self.assertEqual(message['path'], reverse('sale_detail', args=[sale.pk]))
        self.assertTrue(message['tag'].startswith('pos-sale.created:'))

    def test_rejected_sale_still_notifies_once(self):
        payload = self.sale_payload(lines=[{'productId': 'x', 'productName': 'Seblak Rindu', 'unitPrice': 12000,
                                            'qty': 1, 'modifiers': [], 'lineTotal': 12000}],
                                    total=12000, payments=[{'method': 'qris', 'amount': 12000}])
        with self.sent() as push, self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.post_event('sale.created', payload).status_code, 422)
            POSProductAlias.objects.create(name='Seblak Rindu', product=self.cinta)
            self.assertEqual(self.post_event('sale.created', payload).status_code, 201)
        push.assert_called_once()
        self.assertEqual(json.loads(push.call_args.args[0])['body'], 'Kasir · Seblak Rindu · QRIS · POS SS1')

    def test_void_notifies_with_who_and_why(self):
        self.post_event('sale.created', self.sale_payload())
        with self.sent() as push, self.captureOnCommitCallbacks(execute=True):
            self.post_event('sale.voided', {'id': SALE_ID, 'invoiceNo': 'SS1-261202-0042', 'total': 38000,
                                            'voidedBy': {'id': 'u1', 'name': 'Rahman', 'role': 'cashier'},
                                            'reason': 'Pesanan batal: pelanggan pergi'})
        message = json.loads(push.call_args.args[0])
        self.assertEqual(message['title'], 'Transaksi dibatalkan · Rp38.000')
        self.assertEqual(message['body'], 'Rahman · No. 0042 · Alasan: Pesanan batal: pelanggan pergi · POS SS1')

    def test_cash_movement_does_not_notify(self):
        with self.sent() as push, self.captureOnCommitCallbacks(execute=True):
            self.post_event('cash.movement', {'id': CASH_ID, 'type': 'out', 'reason': 'Belanja', 'amount': 5000,
                                              'occurredAt': self.when})
        push.assert_not_called()

    def test_push_payload_goes_to_owner_devices(self):
        from unittest import mock
        from django.test import override_settings
        from core.attendance_notifications import send_owner_push
        from core.portal_models import AttendancePushSubscription
        AttendancePushSubscription.objects.create(
            user=self.owner, endpoint='https://fcm.googleapis.com/fcm/send/abc', p256dh='k', auth='a')
        with override_settings(ERP_PUSH_PUBLIC_KEY='pub', ERP_PUSH_PRIVATE_KEY='priv', ERP_PUSH_SUBJECT='mailto:x@example.com'), \
                mock.patch('pywebpush.webpush') as webpush:
            send_owner_push('{"kind": "pos"}', ttl=60)
        webpush.assert_called_once()
        self.assertEqual(webpush.call_args.kwargs['data'], '{"kind": "pos"}')
        self.assertEqual(webpush.call_args.kwargs['ttl'], 60)
