from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import menu_insights as mi
from .models import Channel, Product, Sale, SaleItem


class MenuInsightsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('menuanalyst', password='testing')
        self.client.force_login(self.user)
        self.offline, _ = Channel.objects.get_or_create(name='Offline')
        self.shopee, _ = Channel.objects.get_or_create(name='ShopeeFood')
        self.products = {}
        for name, price, cost, kind in [
            ('Seblak Original', 15000, 6000, 'main'), ('Seblak Seafood', 28000, 12000, 'main'),
            ('Seblak Ceker', 20000, 15000, 'main'), ('Seblak Jamur', 18000, 15000, 'main'),
            ('Telur', 4000, 2000, 'addon'), ('Seblak Lama', 15000, 6000, 'main'),
        ]:
            self.products[name] = Product.objects.create(name=name, price=price, manual_cost=cost, sales_kind=kind)

    def sell(self, day, channel, items):
        sale = Sale.objects.create(date=day, channel=channel, channel_name=channel.name,
                                   subtotal=0, net_revenue=0, created_by=self.user)
        for name, quantity in items:
            product = self.products[name]
            SaleItem.objects.create(sale=sale, product=product, product_name=name, quantity=quantity,
                                    unit_price=product.price, unit_cost=product.manual_cost)

    def test_page_renders_charts_insights_and_quadrants(self):
        start = date(2026, 10, 1)
        for offset in range(10):
            day = start + timedelta(days=offset)
            self.sell(day, self.offline, [('Seblak Original', 10), ('Seblak Ceker', 8), ('Telur', 6), ('Seblak Jamur', 1)])
            self.sell(day, self.shopee, [('Seblak Original', 4), ('Seblak Seafood', 1)])
        # Periode pembanding: Seafood dulu jauh lebih laris.
        self.sell(date(2026, 9, 25), self.offline, [('Seblak Seafood', 30), ('Seblak Lama', 8)])

        response = self.client.get(reverse('menu_sales'), {'start': '2026-10-01', 'end': '2026-10-10'})
        self.assertEqual(response.status_code, 200)
        ctx = response.context
        self.assertEqual(ctx['top_bars'][0]['row']['name'], 'Seblak Original')
        self.assertEqual([c['name'] for c in ctx['channel_mix']], ['Offline', 'ShopeeFood'])
        self.assertTrue(ctx['trend']['has_data'])
        self.assertEqual(len(ctx['trend']['buckets']), 10)
        groups = {g['key']: [r['name'] for r in g['rows']] for g in ctx['engineering']['groups']}
        # Add-on tidak dibandingkan dengan menu utama secara default.
        self.assertNotIn('Telur', sum(groups.values(), []))
        self.assertIn('Seblak Original', groups['star'])
        self.assertIn('Seblak Ceker', groups['plowhorse'])
        self.assertIn('Seblak Seafood', groups['puzzle'])
        self.assertIn('Seblak Jamur', groups['dog'])
        self.assertEqual(ctx['movers']['falling'][0]['name'], 'Seblak Seafood')
        self.assertEqual(ctx['movers']['lost'][0]['name'], 'Seblak Lama')
        self.assertIn('Seblak Lama', [p.name for p in ctx['unsold']])
        self.assertContains(response, 'Insight untuk pengembangan menu')
        self.assertContains(response, 'Menu engineering')
        self.assertContains(response, 'Turun paling tajam')

    def test_margin_uses_recorded_price_and_channel_cost(self):
        product = self.products['Seblak Original']
        product.hpp_shopeefood = D(8000)
        product.save()
        row = {'name': 'Seblak Original', 'quantity': D(10), 'priced_quantity': D(10), 'amount': D(160000),
               'channels': {'Offline': D(5), 'ShopeeFood': D(5)}}
        mi.attach_margin([row], [product])
        self.assertEqual(row['unit_price'], D(16000))
        self.assertEqual(row['unit_cost'], D(7000))
        self.assertEqual(row['unit_margin'], D(9000))

    def test_empty_period_and_presets(self):
        response = self.client.get(reverse('menu_sales'), {'preset': '7'})
        self.assertEqual(response.status_code, 200)
        today = timezone.localdate()
        self.assertEqual(response.context['filters'].cleaned_data['start'], today - timedelta(days=6))
        self.assertEqual(response.context['active_preset'], '7')
        self.assertIsNone(response.context['engineering'])
        self.assertFalse(response.context['trend']['has_data'])
        self.assertContains(response, 'Belum ada rincian item')

    def test_weekly_buckets_for_long_ranges(self):
        trend = mi.daily_trend({}, date(2026, 1, 1), date(2026, 3, 31))
        self.assertTrue(trend['weekly'])
        self.assertEqual(trend['buckets'][0]['end'], date(2026, 1, 7))
        self.assertEqual(trend['buckets'][-1]['end'], date(2026, 3, 31))
