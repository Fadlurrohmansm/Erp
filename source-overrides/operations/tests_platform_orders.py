import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from tenancy.models import Branch
from tenancy.scope import current_branch

from .models import PlatformOrder, Sale
from .platform_orders import parse_platform_xlsx

HEADERS = ['Store ID', 'Store Name', 'Delivery Type', 'Order ID', 'Complete Time', 'Cancel Time', 'Order Status',
           'Cancel Reason', 'Food original price', 'Item discounts', 'Flash sale discount', 'Surcharge fee',
           'Merchant Prepaid Subsidy', 'Platform Flash Sale Subsidy', 'Food Voucher Subsidy', 'Food Direct Discount',
           'Transaction Amount', 'Cheap Meal Price', 'Cheap Meal Note', 'Earnings']


def order(store, name, oid, when, gross, item=0, voucher=0, net=None, status='Completed', reason=None):
    net = gross - item - voucher if net is None else net
    done, cancel = (when, None) if status == 'Completed' else (None, when)
    return [store, name, 'Platform Delivery', oid, done, cancel, status, reason, str(gross), str(item), '0', '0', '0', '0',
            str(voucher), '0', str(net), None, None, str(net)]


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    ws.append(HEADERS)
    for row in rows:
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class PlatformOrderImportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('owner', 'o@example.com', 'testing')
        self.client.force_login(self.user)
        Branch.objects.all().update(name='Sigura-gura')
        self.sigura = Branch.objects.get()
        self.kepanjen = Branch.objects.create(name='Kepanjen')
        day = timezone.localdate() - timedelta(days=1)
        when = day.strftime('%d %b %Y') + ' 21:21'
        self.day = day
        self.raw = xlsx([
            order('216', 'Seblak Sayank Sigura-gura', '1001', when, 38920, item=9720),
            order('216', 'Seblak Sayank Sigura-gura', '1002', when, 21420, voucher=2828),
            # Kepanjen: Earnings 1.000 lower than price minus voucher (unitemised deduction).
            order('233', 'Seblak Sayank - Kepanjen', '2001', when, 24420, voucher=4373, net=19047),
            order('233', 'Seblak Sayank - Kepanjen', '2002', when, 49000, voucher=8280, status='Cancelled', reason='Outlet tutup'),
        ])

    def test_parse_and_reconcile_earnings(self):
        parsed = parse_platform_xlsx(self.raw)
        self.assertEqual(len(parsed['orders']), 4)
        kep = next(o for o in parsed['orders'] if o['order_id'] == '2001')
        self.assertEqual((kep['voucher_amount'], kep['other_fees'], kep['net_revenue']), ('4373', '1000', '19047'))
        self.assertEqual(parsed['stores'], {'216': 'Seblak Sayank Sigura-gura', '233': 'Seblak Sayank - Kepanjen'})

    def test_rejects_bad_files(self):
        when = self.day.strftime('%d %b %Y') + ' 10:00'
        bad = [
            xlsx([order('1', 'X', '9', when, 1000), order('1', 'X', '9', when, 1000)]),  # duplicate ID
            xlsx([order('1', 'X', '9', when, 1000, net=1500)]),  # earnings above price
            xlsx([order('1', 'X', '9', when, 1000, status='Refunded')]),
            xlsx([order('1', 'X', '9', '01 Jan 2099 10:00', 1000)]),
        ]
        for raw in bad:
            with self.assertRaises(ValidationError):
                parse_platform_xlsx(raw)

    def test_command_imports_each_branch_and_is_repeatable(self):
        out = io.StringIO()
        call_command('import_platform_orders', self._path(), hpp_rate=Decimal('35'), stdout=out)
        self.assertIn('3 pesanan selesai, pendapatan bersih Rp66.839', out.getvalue())
        sales = {s.branch.name: s for s in Sale._base_manager.all()}
        self.assertEqual(sales['Sigura-gura'].net_revenue, Decimal('47792'))
        self.assertEqual(sales['Sigura-gura'].order_count, 2)
        self.assertEqual(sales['Kepanjen'].net_revenue, Decimal('19047'))
        self.assertEqual(sales['Kepanjen'].other_fees, Decimal('1000'))
        self.assertTrue(sales['Kepanjen'].cost_estimated)
        self.assertEqual(PlatformOrder._base_manager.count(), 4)
        self.assertEqual(PlatformOrder._base_manager.get(order_id='2002').sale, None)
        out = io.StringIO()
        call_command('import_platform_orders', self._path(), hpp_rate=Decimal('35'), stdout=out)
        self.assertIn('0 pesanan selesai', out.getvalue())
        self.assertEqual(Sale._base_manager.count(), 2)

    def test_command_requires_branch_for_unknown_store(self):
        when = self.day.strftime('%d %b %Y') + ' 10:00'
        self.raw = xlsx([order('77', 'Seblak Sayank Lawang', '5', when, 1000)])
        with self.assertRaises(CommandError):
            call_command('import_platform_orders', self._path(), hpp_rate=Decimal('0'), stdout=io.StringIO())
        call_command('import_platform_orders', self._path(), hpp_rate=Decimal('0'), store=['77=kepanjen'], stdout=io.StringIO())
        self.assertEqual(PlatformOrder._base_manager.get().branch, self.kepanjen)

    def test_web_upload_imports_only_active_branch(self):
        url = reverse('sale_import')
        response = self.client.post(url, {'action': 'preview', 'file': SimpleUploadedFile('pesanan.xlsx', self.raw)})
        self.assertContains(response, 'Rp47.792')
        self.assertContains(response, 'pilih cabang Kepanjen')
        draft_id = self.client.session['csv_import_draft']['draft_id']
        response = self.client.post(url, {'action': 'commit', 'draft_id': draft_id, 'complete': 'on', 'cost_0': '10000'})
        self.assertEqual(response.status_code, 302)
        token = current_branch.set(self.sigura.pk)
        try:
            self.assertEqual(Sale.objects.get().net_revenue, Decimal('47792'))
        finally:
            current_branch.reset(token)
        # Same file again in the same branch: nothing new.
        response = self.client.post(url, {'action': 'preview', 'file': SimpleUploadedFile('pesanan.xlsx', self.raw)})
        self.assertContains(response, 'sudah tercatat')
        # Switch to Kepanjen and upload the same file.
        session = self.client.session
        session['branch_id'] = self.kepanjen.pk
        session.save()
        response = self.client.post(url, {'_branch_id': self.kepanjen.pk, 'action': 'preview',
                                          'file': SimpleUploadedFile('pesanan.xlsx', self.raw)})
        self.assertContains(response, 'Rp19.047')
        draft_id = self.client.session['csv_import_draft']['draft_id']
        response = self.client.post(url, {'_branch_id': self.kepanjen.pk, 'action': 'commit', 'draft_id': draft_id,
                                          'complete': 'on', 'cost_0': '5000'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Sale._base_manager.count(), 2)
        self.assertEqual(PlatformOrder._base_manager.filter(branch=self.kepanjen).count(), 2)

    def test_api_requires_token_and_imports_all_branches(self):
        import os
        from unittest import mock
        from .models import BusinessSettings
        url = reverse('api_import_platform_orders')
        self.client.logout()
        token = 'x' * 32
        with mock.patch.dict(os.environ, {'ERP_IMPORT_TOKEN': token}):
            self.assertEqual(self.client.post(url, self.raw, content_type='application/octet-stream').status_code, 403)
            auth = {'HTTP_AUTHORIZATION': f'Bearer {token}'}
            response = self.client.post(url, self.raw, content_type='application/octet-stream', **auth)
            self.assertEqual(response.status_code, 400)  # HPP % not set yet
            BusinessSettings.objects.update_or_create(pk=1, defaults={'import_hpp_rate': Decimal('35')})
            response = self.client.post(url, {'file': SimpleUploadedFile('pesanan.xlsx', self.raw)}, **auth)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()['net_revenue'], '66839')
            self.assertEqual(Sale._base_manager.count(), 2)
            response = self.client.post(url, self.raw, content_type='application/octet-stream', **auth)
            self.assertIn('Tidak ada pesanan baru', response.json()['message'])
        self.assertEqual(self.client.post(url, self.raw, content_type='application/octet-stream',
                                          HTTP_AUTHORIZATION=f'Bearer {token}').status_code, 403)

    def test_pending_import_from_environment(self):
        import base64
        import os
        from unittest import mock
        env = {'ERP_PENDING_IMPORT_B64': base64.b64encode(self.raw).decode(), 'ERP_PENDING_IMPORT_HPP_RATE': '30'}
        with mock.patch.dict(os.environ, env):
            out = io.StringIO()
            call_command('import_pending_platform_orders', stdout=out)
            self.assertIn('3 pesanan, pendapatan bersih Rp66.839', out.getvalue())
            call_command('import_pending_platform_orders', stdout=io.StringIO())
        self.assertEqual(Sale._base_manager.count(), 2)
        self.assertEqual(Sale._base_manager.get(branch=self.kepanjen).cost, Decimal('7326'))

    def test_reimport_after_void(self):
        call_command('import_platform_orders', self._path(), hpp_rate=Decimal('0'), stdout=io.StringIO())
        Sale._base_manager.filter(branch=self.kepanjen).update(status='void')
        out = io.StringIO()
        call_command('import_platform_orders', self._path(), hpp_rate=Decimal('40'), stdout=out)
        self.assertIn('1 pesanan selesai', out.getvalue())
        sale = Sale._base_manager.get(branch=self.kepanjen, status='posted')
        self.assertEqual(sale.cost, Decimal('9768'))
        self.assertEqual(PlatformOrder._base_manager.get(order_id='2001').sale, sale)

    def _path(self):
        import tempfile
        handle = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
        handle.write(self.raw)
        handle.close()
        self.addCleanup(lambda: __import__('os').unlink(handle.name))
        return handle.name
