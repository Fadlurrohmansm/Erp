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

    def test_empty_and_login(self):
        self.assertContains(self.page(), 'Belum ada shift pada periode ini')
        self.client.logout()
        self.assertEqual(self.client.get(reverse('shift_history')).status_code, 302)
