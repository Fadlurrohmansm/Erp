from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from tenancy.models import Branch
from .models import Channel, Sale, SalesTarget
from .sales_target import progress, targets_for


class SalesTargetTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('target-owner', password='testing')
        self.client.force_login(self.owner)
        self.branch = Branch.objects.order_by('pk').first()
        self.channel, _ = Channel.objects.get_or_create(name='Offline')

    def sale(self, day, gross):
        Sale.objects.create(date=day, channel=self.channel, channel_name='Offline', subtotal=gross, net_revenue=gross,
                            order_count=1, created_by=self.owner)

    def test_owner_sets_target_on_page(self):
        response = self.client.post(reverse('sales_target'), {'month': '2026-11', 'daily_target': '1000000', 'monthly_target': ''})
        self.assertEqual(response.status_code, 302)
        target = SalesTarget.objects.get()
        self.assertEqual((target.month, target.daily_target, target.monthly_target), (date(2026, 11, 1), Decimal('1000000'), 0))
        # An empty monthly target is the daily one times the days of the month.
        self.assertEqual(targets_for(date(2026, 11, 1)), (Decimal('1000000'), Decimal('30000000')))
        self.client.post(reverse('sales_target'), {'month': '2026-11', 'daily_target': '1200000', 'monthly_target': '35000000'})
        self.assertEqual(SalesTarget.objects.count(), 1)

    def test_empty_target_rejected(self):
        response = self.client.post(reverse('sales_target'), {'month': '2026-11', 'daily_target': '', 'monthly_target': ''})
        self.assertContains(response, 'Isi target harian atau bulanan')
        self.assertFalse(SalesTarget.objects.exists())

    def test_target_carries_into_later_months(self):
        SalesTarget.objects.create(branch=self.branch, month=date(2026, 9, 1), daily_target=500000, monthly_target=15000000)
        self.assertEqual(targets_for(date(2026, 12, 1)), (Decimal('500000'), Decimal('15000000')))
        self.assertEqual(targets_for(date(2026, 8, 1)), (0, 0))

    def test_progress_and_pace(self):
        SalesTarget.objects.create(branch=self.branch, month=date(2026, 11, 1), daily_target=1000000, monthly_target=30000000)
        self.sale(date(2026, 11, 1), Decimal('5000000'))
        self.sale(date(2026, 11, 10), Decimal('800000'))
        self.sale(date(2026, 11, 11), Decimal('9999999'))  # after the picked day, not counted
        p = progress(date(2026, 11, 10))
        self.assertEqual(p['day_gross'], Decimal('800000'))
        self.assertEqual(p['day_left'], Decimal('200000'))
        self.assertEqual(p['month_gross'], Decimal('5800000'))
        self.assertEqual(p['expected'], Decimal('10000000'))
        self.assertEqual(p['ahead'], Decimal('-4200000'))
        self.assertEqual(p['days_left'], 20)
        self.assertEqual(round(p['month_pct']), 19)

    def test_no_target_no_progress(self):
        self.assertIsNone(progress(date(2026, 11, 10)))

    def test_targets_are_per_branch(self):
        other = Branch.objects.create(name='Cabang Target')
        SalesTarget.objects.create(branch=other, month=timezone.localdate().replace(day=1), daily_target=999)
        self.assertNotContains(self.client.get(reverse('dashboard')), 'dari target harian')

    def test_dashboard_shows_target_card(self):
        today = timezone.localdate()
        SalesTarget.objects.create(branch=self.branch, month=today.replace(day=1), daily_target=1000000)
        page = self.client.get(reverse('dashboard'))
        self.assertContains(page, 'Target penjualan')
        self.assertContains(page, 'dari target harian')
        page = self.client.get(reverse('sales_target'))
        self.assertContains(page, '6 bulan terakhir')
