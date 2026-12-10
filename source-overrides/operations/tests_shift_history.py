from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .tests_pos_api import PosApiBase


class ShiftHistoryTests(PosApiBase):
    """Riwayat shift: POS shifts over a period, paired, charted and summed per cashier."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.push = mock.patch('core.attendance_notifications.send_owner_push')
        self.push.start()
        self.addCleanup(self.push.stop)
        self.today = timezone.localdate()

    def shift(self, sid, day, cashier, opened='08:00', closed='16:00', diff=0, sales=500000, cash=300000, qris=200000):
        d = day.isoformat()
        self.when = f'{d}T{opened}:00+07:00'
        self.post_event('shift.opened', {'id': sid, 'openedAt': f'{d}T{opened}:00+07:00', 'openingCash': 100000,
                                         'cashier': {'id': cashier, 'name': cashier}})
        if closed:
            self.when = f'{d}T{closed}:00+07:00'
            self.post_event('shift.closed', {'id': sid, 'closedBy': {'name': cashier}, 'closedAt': f'{d}T{closed}:00+07:00',
                                             'salesTotal': sales, 'salesCount': 10, 'cashSales': cash, 'qrisSales': qris,
                                             'voidCount': 0, 'expectedCash': 400000, 'countedCash': 400000 + diff,
                                             'difference': diff})

    def page(self, **params):
        res = self.client.get(reverse('shift_history'), params)
        self.assertEqual(res.status_code, 200)
        return res

    def test_summary_charts_and_people(self):
        yesterday = self.today - timedelta(days=1)
        self.shift('A1', yesterday, 'Rahman', diff=-5000)
        self.shift('A2', yesterday, 'Sari', opened='16:00', closed='22:30', diff=2000)
        self.shift('A3', self.today, 'Rahman', closed=None)
        res = self.page()
        summary = res.context['summary']
        self.assertEqual((summary['shifts'], summary['closed'], summary['running']), (3, 2, 1))
        self.assertEqual(summary['sales'], Decimal('1000000'))
        self.assertEqual((summary['short'], summary['over'], summary['difference']),
                         (Decimal('-5000'), Decimal('2000'), Decimal('-3000')))
        self.assertEqual(summary['accuracy'], 0)
        lanes = {lane['day']: lane for lane in res.context['timeline']['lanes']}
        self.assertEqual(len(lanes), 14)
        self.assertEqual(len(lanes[yesterday]['bars']), 2)
        self.assertEqual([b['tone'] for b in res.context['differences']['bars']], ['kurang', 'lebih'])
        people = {p['name']: p for p in res.context['people']}
        self.assertEqual(people['Rahman']['shifts'], 2)
        self.assertEqual(people['Sari']['over'], Decimal('2000'))
        self.assertContains(res, 'Jam kerja kasir')
        self.assertContains(res, 'Berjalan')

    def test_period_and_cashier_filters(self):
        self.shift('B1', self.today - timedelta(days=10), 'Rahman')
        self.shift('B2', self.today, 'Sari')
        self.assertEqual(len(self.page(range=7).context['shifts']), 1)
        self.assertEqual(len(self.page(range=14).context['shifts']), 2)
        only = self.page(range=14, cashier='Sari').context['shifts']
        self.assertEqual([s['cashier'] for s in only], ['Sari'])
        self.assertEqual(self.page(range=14, cashier='Nobody').context['cashier'], '')
        month = self.page(month=self.today.strftime('%Y-%m'))
        self.assertEqual(month.context['period']['key'], 'month')
        self.assertEqual(self.page(range='abc').context['period']['key'], '14')

    def test_today_yesterday_and_date_range(self):
        yesterday = self.today - timedelta(days=1)
        self.shift('C1', self.today - timedelta(days=5), 'Rahman')
        self.shift('C2', yesterday, 'Sari')
        self.shift('C3', self.today, 'Rahman')
        today = self.page(range='today')
        self.assertEqual([s['id'] for s in today.context['shifts']], ['C3'])
        self.assertEqual((today.context['period']['label'], today.context['period']['single']), ('Hari ini', True))
        self.assertTrue(today.context['sales']['per_shift'])
        self.assertEqual(len(today.context['timeline']['lanes']), 1)
        self.assertContains(today, 'Penjualan kasir per shift')
        self.assertEqual([s['id'] for s in self.page(range='yesterday').context['shifts']], ['C2'])
        span = self.page(start=(self.today - timedelta(days=5)).isoformat(), end=yesterday.isoformat())
        self.assertEqual(span.context['period']['key'], 'custom')
        self.assertEqual(sorted(s['id'] for s in span.context['shifts']), ['C1', 'C2'])
        self.assertFalse(span.context['sales'].get('per_shift'))
        # reversed dates are put in order, a future end stops at today
        flipped = self.page(start=self.today.isoformat(), end=yesterday.isoformat()).context['period']
        self.assertEqual((flipped['start'], flipped['end']), (yesterday, self.today))
        future = self.page(start=yesterday.isoformat(), end=(self.today + timedelta(days=9)).isoformat())
        self.assertEqual(future.context['period']['end'], self.today)

    def test_long_range_is_capped(self):
        res = self.page(start='2020-01-01', end=self.today.isoformat())
        period = res.context['period']
        self.assertEqual((period['end'] - period['start']).days, 91)
        self.assertEqual(self.page(start='bukan-tanggal').context['period']['key'], '14')

    def test_overnight_shift_pairs_with_next_day_close(self):
        d = self.today - timedelta(days=1)
        self.when = f'{d.isoformat()}T22:00:00+07:00'
        self.post_event('shift.opened', {'id': 'N1', 'openedAt': self.when, 'cashier': {'name': 'Rahman'}})
        self.when = f'{self.today.isoformat()}T02:00:00+07:00'
        self.post_event('shift.closed', {'id': 'N1', 'closedAt': self.when, 'salesTotal': 100000, 'difference': 0})
        res = self.page()
        (row,) = res.context['shifts']
        self.assertEqual(row['day'], d)
        self.assertTrue(row['closed'])
        (bar,) = [b for lane in res.context['timeline']['lanes'] for b in lane['bars']]
        self.assertTrue(bar['overnight'])

    def owner_sale(self, n, at, shift_id=None, cash=20000, qris=18000):
        self.when = f'{self.today.isoformat()}T{at}:00+07:00'
        payload = self.sale_payload(id=f'01JEXABCDEFGHJKMNPQRSTV{n:03d}', invoiceNo=f'SS1-OWNER-{n}',
                                    cashier={'id': 'o1', 'name': 'Fadlur', 'role': 'owner'}, shiftId=shift_id,
                                    payments=[{'method': 'cash', 'amount': cash, 'tendered': cash, 'change': 0},
                                              {'method': 'qris', 'amount': qris}])
        res = self.post_event('sale.created', payload)
        self.assertEqual(res.status_code, 201, res.content)
        return payload

    def test_missed_order_after_close_joins_its_shift(self):
        yesterday = self.today - timedelta(days=1)
        self.shift('L1', yesterday, 'Rahman', opened='16:00', closed='22:30', diff=38000)
        self.when = f'{yesterday.isoformat()}T22:10:00+07:00'
        payload = self.sale_payload(id='01JEXABCDEFGHJKMNPQRSTV901', invoiceNo='SS1-LATE-1', shiftId='L1',
                                    addedAfterClose=True, enteredAt=f'{self.today.isoformat()}T09:00:00+07:00',
                                    lateNote='lupa input', cashier={'id': 'o1', 'name': 'Fadlur', 'role': 'owner'},
                                    payments=[{'method': 'cash', 'amount': 38000, 'tendered': 38000, 'change': 0}])
        res = self.post_event('sale.created', payload)
        self.assertEqual(res.status_code, 201, res.content)
        (row,) = self.page(range='yesterday').context['shifts']
        self.assertEqual(row['kind'], 'shift')
        self.assertEqual((row['sales_total'], row['sales_count'], row['cash_sales']),
                         (Decimal('538000'), 11, Decimal('338000')))
        self.assertEqual((row['expected_cash'], row['difference'], row['late_count']), (Decimal('438000'), Decimal('0'), 1))
        daily = self.client.get(reverse('daily_report'), {'day': yesterday.isoformat()})
        (shift,) = daily.context['shifts']
        self.assertEqual((shift['sales_total'], shift['difference']), (Decimal('538000'), Decimal('0')))
        self.assertContains(daily, 'transaksi susulan yang dicatat setelah shift ditutup: lupa input')
        from operations.models import Sale
        self.assertIn('susulan: lupa input', Sale.objects.get(token__isnull=False, notes__contains='SS1-LATE-1').notes)

    def test_owner_sales_become_owner_kasir(self):
        self.shift('S1', self.today, 'Rahman', diff=0)
        self.owner_sale(1, '10:05')
        voided = self.owner_sale(2, '13:30')
        self.owner_sale(3, '19:45', cash=0, qris=38000)
        self.owner_sale(4, '12:00', shift_id='S1')  # an older owner sale inside a cashier shift: not counted again
        self.when = f'{self.today.isoformat()}T14:00:00+07:00'
        self.post_event('sale.voided', {'id': voided['id'], 'reason': 'Dobel input', 'voidedBy': {'name': 'Fadlur'}})
        res = self.page(range='today')
        owner = [s for s in res.context['shifts'] if s['kind'] == 'owner']
        self.assertEqual(len(owner), 1)
        row = owner[0]
        self.assertEqual((row['cashier'], row['opened_at'], row['closed_at']), ('Owner Kasir', '10.05', '19.45'))
        self.assertEqual((row['sales_count'], row['void_count']), (2, 1))
        self.assertEqual((row['sales_total'], row['cash_sales'], row['qris_sales']),
                         (Decimal('76000'), Decimal('20000'), Decimal('56000')))
        summary = res.context['summary']
        # the cash count only knows Rahman's shift: Owner Kasir adds sales, not a "kas pas" shift
        self.assertEqual((summary['counted'], summary['pas'], summary['accuracy']), (1, 1, 100))
        self.assertEqual(summary['sales'], Decimal('576000'))
        self.assertEqual([b['row']['kind'] for b in res.context['differences']['bars']], ['shift'])
        people = {p['name']: p for p in res.context['people']}
        self.assertTrue(people['Owner Kasir']['owner'])
        self.assertEqual(people['Owner Kasir']['cash'], Decimal('20000'))
        self.assertContains(res, 'Tanpa hitung kas')
        self.assertContains(res, 'Dipegang owner')
        # drawer cash and QRIS with the owner's sales added, for the period and on the owner's day
        combined = res.context['combined']
        self.assertEqual((combined['cash']['shift'], combined['cash']['owner'], combined['cash']['total']),
                         (Decimal('300000'), Decimal('20000'), Decimal('320000')))
        self.assertEqual((combined['qris']['shift'], combined['qris']['owner'], combined['qris']['total']),
                         (Decimal('200000'), Decimal('56000'), Decimal('256000')))
        self.assertEqual(combined['total'], Decimal('576000'))
        self.assertEqual(row['combined'], combined)
        self.assertContains(res, 'Kasir + owner')
        self.assertIsNone(self.page(range='yesterday').context['combined'])
        only = self.page(range='today', cashier='Owner Kasir').context['shifts']
        self.assertEqual([s['kind'] for s in only], ['owner'])

    def test_empty_and_login(self):
        self.assertContains(self.page(), 'Belum ada shift pada periode ini')
        self.client.logout()
        self.assertEqual(self.client.get(reverse('shift_history')).status_code, 302)
