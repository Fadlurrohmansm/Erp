from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .models import Channel, Sale
from .tests_pos_api import CASH_ID, SALE_ID, PosApiBase


class DailyReportTests(PosApiBase):
    """Laporan harian: one day of POS and platform money, shifts, menu and voids."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.push = mock.patch('core.attendance_notifications.send_owner_push')
        self.push.start()
        self.addCleanup(self.push.stop)
        self.day = timezone.localdate()

    def online(self, name, gross, net, orders=1):
        channel, _ = Channel.objects.get_or_create(name=name)
        Sale.objects.create(date=self.day, channel=channel, channel_name=name, subtotal=gross, net_revenue=net,
                            order_count=orders, created_by=self.owner)

    def report(self, day=None):
        res = self.client.get(reverse('daily_report'), {'day': (day or self.day).isoformat()})
        self.assertEqual(res.status_code, 200)
        return res

    def test_money_by_source(self):
        self.post_event('sale.created', self.sale_payload())  # Rp20.000 cash + Rp18.000 QRIS
        self.online('GrabFood', 100000, 80000, orders=3)
        self.online('GoFood', 50000, 40000)
        money = self.report().context['money']
        rows = {r['key']: r for r in money['rows']}
        self.assertEqual(rows['cash']['amount'], Decimal('20000'))
        self.assertEqual(rows['qris']['amount'], Decimal('18000'))
        self.assertEqual((rows['grabfood']['amount'], rows['grabfood']['fees']), (Decimal('80000'), Decimal('20000')))
        self.assertEqual(rows['shopeefood']['amount'], 0)
        self.assertEqual(money['total'], Decimal('158000'))
        self.assertEqual(money['cash'], Decimal('20000'))
        self.assertEqual(money['noncash'], Decimal('138000'))
        self.assertEqual(money['online_net'], Decimal('120000'))

    def test_shift_pairs_open_and_close(self):
        self.post_event('shift.opened', {'id': 'S1', 'openedAt': f'{self.when[:10]}T08:02:00+07:00',
                                         'openingCash': 200000, 'cashier': {'id': 'u1', 'name': 'Rahman'}})
        self.post_event('shift.closed', {'id': 'S1', 'closedBy': {'id': 'u1', 'name': 'Rahman'},
                                         'closedAt': f'{self.when[:10]}T21:30:00+07:00', 'salesTotal': 1250000,
                                         'salesCount': 34, 'cashSales': 700000, 'qrisSales': 550000,
                                         'voidCount': 1, 'expectedCash': 900000, 'countedCash': 898000,
                                         'difference': -2000})
        self.post_event('shift.opened', {'id': 'S2', 'openedAt': f'{self.when[:10]}T22:00:00+07:00',
                                         'openingCash': 100000, 'cashier': {'id': 'u2', 'name': 'Sari'}})
        res = self.report()
        first, second = res.context['shifts']
        self.assertEqual((first['cashier'], first['opened_at'], first['closed_at']), ('Rahman', '08.02', '21.30'))
        self.assertEqual(first['difference'], Decimal('-2000'))
        self.assertFalse(second['closed'])
        self.assertContains(res, 'Kurang')
        self.assertContains(res, 'Berjalan')

    def test_voids_with_reason_and_cash_movements(self):
        self.post_event('sale.created', self.sale_payload())
        self.post_event('sale.voided', {'id': SALE_ID, 'invoiceNo': 'SS1-261202-0042', 'total': 38000,
                                        'voidedBy': {'id': 'u1', 'name': 'Rahman', 'role': 'cashier'},
                                        'reason': 'Pesanan batal: pelanggan pergi'})
        self.post_event('cash.movement', {'id': CASH_ID, 'type': 'out', 'reason': 'Beli gas', 'amount': 25000,
                                          'occurredAt': self.when, 'user': {'id': 'u1', 'name': 'Rahman'}})
        res = self.report()
        activity = res.context['activity']
        (void,) = activity['voids']
        self.assertEqual((void['by'], void['invoice'], void['amount']), ('Rahman', '0042', Decimal('38000')))
        self.assertEqual(activity['cash_out'], Decimal('25000'))
        self.assertEqual(res.context['money']['total'], 0)  # a void counts nowhere
        self.assertContains(res, 'Pesanan batal: pelanggan pergi')
        self.assertContains(res, 'Beli gas')

    def test_menu_sold(self):
        self.post_event('sale.created', self.sale_payload())
        menu = self.report().context['menu']
        self.assertEqual([(r['name'], r['quantity']) for r in menu['main']], [('Seblak Cinta', 2)])
        self.assertIn('Telor', [r['name'] for r in menu['extra']])

    def test_other_days_and_bad_input(self):
        self.post_event('sale.created', self.sale_payload())
        yesterday = self.report(self.day - timedelta(days=1))
        self.assertEqual(yesterday.context['money']['total'], 0)
        self.assertEqual(yesterday.context['next_day'], self.day.isoformat())
        today = self.client.get(reverse('daily_report'), {'day': 'nonsense'})
        self.assertEqual(today.context['day'], self.day)
        self.assertIsNone(today.context['next_day'])

    def outlet_sale(self, gross, method):
        channel, _ = Channel.objects.get_or_create(name='Offline')
        Sale.objects.create(date=self.day, channel=channel, channel_name='Offline', subtotal=gross, net_revenue=gross,
                            order_count=1, payment_method=method, created_by=self.owner)

    def test_bank_is_qris_transfer_and_online_after_fees(self):
        self.post_event('sale.created', self.sale_payload())  # Rp20.000 cash + Rp18.000 QRIS
        self.online('GrabFood', 100000, 80000, orders=3)
        self.online('GoFood', 50000, 40000)
        self.outlet_sale(25000, 'transfer')
        money = self.report().context['money']
        self.assertEqual(money['bank'], Decimal('163000'))  # 18.000 + 25.000 + 80.000 + 40.000
        self.assertEqual(money['cash'], Decimal('20000'))
        self.assertEqual(money['unclear'], 0)
        self.assertEqual([r['key'] for r in money['bank_rows']], ['qris', 'transfer', 'grabfood', 'gofood', 'shopeefood'])
        self.assertEqual(money['bank'] + money['cash'], money['total'])

    def test_unknown_payment_counts_in_neither(self):
        self.outlet_sale(30000, 'unknown')
        self.online('ShopeeFood', 40000, 32000)
        res = self.report()
        money = res.context['money']
        self.assertEqual((money['bank'], money['cash'], money['unclear']), (Decimal('32000'), 0, Decimal('30000')))
        self.assertContains(res, 'belum jelas tunai atau non-tunai')

    def test_dashboard_cards_for_the_picked_day(self):
        self.post_event('sale.created', self.sale_payload())
        self.online('GoFood', 50000, 40000)
        self.post_event('cash.movement', {'id': CASH_ID, 'type': 'out', 'reason': 'Beli gas', 'amount': 5000,
                                          'occurredAt': self.when, 'user': {'id': 'u1', 'name': 'Rahman'}})
        res = self.client.get(reverse('dashboard'), {'day': self.day.isoformat()})
        self.assertEqual(res.status_code, 200)
        payout = res.context['payout']
        self.assertEqual((payout['bank'], payout['cash']), (Decimal('58000'), Decimal('20000')))
        self.assertEqual((payout['cash_out'], payout['cash_left']), (Decimal('5000'), Decimal('15000')))
        self.assertContains(res, 'Masuk rekening')
        self.assertContains(res, 'Sisa tunai')
        self.assertContains(res, 'Rp58.000')
        other = self.client.get(reverse('dashboard'), {'day': (self.day - timedelta(days=1)).isoformat()})
        self.assertEqual((other.context['payout']['bank'], other.context['payout']['cash']), (0, 0))
        self.assertEqual(other.context['payout']['cash_out'], 0)
        self.assertNotContains(other, 'Masih berjalan')

    def test_cash_left_counts_the_drawer_float_once(self):
        # the 8 Dec case: float 17.000, cashier cash 171.000, tea 24.000 out, owner cash 10.000 after closing
        day = self.when[:10]
        self.post_event('shift.opened', {'id': 'S1', 'openedAt': f'{day}T12:42:00+07:00', 'openingCash': 17000,
                                         'cashier': {'id': 'u1', 'name': 'Rahman'}})
        self.post_event('shift.closed', {'id': 'S1', 'closedAt': f'{day}T22:17:00+07:00', 'openingCash': 17000,
                                         'cashSales': 171000, 'expectedCash': 164000, 'countedCash': 164000,
                                         'difference': 0, 'closedBy': {'id': 'u1', 'name': 'Rahman'}})
        self.outlet_sale(181000, 'cash')
        self.post_event('cash.movement', {'id': CASH_ID, 'type': 'out', 'reason': 'Bayar teh', 'amount': 24000,
                                          'occurredAt': self.when, 'user': {'id': 'u1', 'name': 'Rahman'}})
        self.post_event('shift.opened', {'id': 'S2', 'openedAt': f'{day}T22:40:00+07:00', 'openingCash': 164000,
                                         'cashier': {'id': 'u2', 'name': 'Sari'}})
        res = self.client.get(reverse('dashboard'), {'day': self.day.isoformat()})
        payout = res.context['payout']
        self.assertEqual(payout['opening_cash'], Decimal('17000'))
        self.assertEqual(payout['cash_left'], Decimal('174000'))
        self.assertContains(res, 'Modal awal laci')

    def test_needs_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse('daily_report')).status_code, 302)
