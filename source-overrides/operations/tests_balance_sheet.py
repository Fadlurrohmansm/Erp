from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from tenancy.models import Branch
from core.models import Employee, Kasbon, Payroll, PayrollPayment
from .balance_sheet import cash_flow, position
from .models import Channel, Expense, FinanceEntry, OpeningBalance, Sale


class BalanceSheetTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('neraca-owner', password='testing')
        self.client.force_login(self.owner)
        self.branch = Branch.objects.order_by('pk').first()
        self.today = timezone.localdate()
        self.start = self.today - timedelta(days=10)

    def open_books(self, **kw):
        values = dict(branch=self.branch, start_date=self.start, cash=Decimal('1000000'), bank=Decimal('5000000'),
                      equipment=Decimal('8000000'), other_assets=0, debts=Decimal('2000000'))
        values.update(kw)
        return OpeningBalance.objects.create(**values)

    def sale(self, day, gross, net=None, channel='Offline', method='cash'):
        ch, _ = Channel.objects.get_or_create(name=channel)
        extra = {'payment_method': method} if channel == 'Offline' else {}
        Sale.objects.create(date=day, channel=ch, channel_name=channel, subtotal=gross, net_revenue=net or gross,
                            order_count=1, created_by=self.owner, **extra)

    def test_setup_page_until_opening_balance_exists(self):
        self.assertRedirects(self.client.get(reverse('balance_sheet')), reverse('opening_balance'))
        response = self.client.post(reverse('opening_balance'), {
            'start_date': self.start.isoformat(), 'cash': '1000000', 'bank': '5000000', 'equipment': '8000000',
            'other_assets': '0', 'debts': '2000000', 'expenses_from': 'cash', 'salaries_from': 'cash'})
        self.assertRedirects(response, reverse('balance_sheet'), fetch_redirect_response=False)
        self.assertEqual(OpeningBalance.objects.get().capital, Decimal('12000000'))
        page = self.client.get(reverse('balance_sheet'))
        self.assertContains(page, 'Seimbang')
        self.assertContains(page, 'Rp12.000.000')

    def test_flows_move_cash_and_bank_and_stay_balanced(self):
        self.open_books()
        day = self.start + timedelta(days=1)
        self.sale(day, Decimal('300000'), method='cash')
        self.sale(day, Decimal('200000'), method='qris')
        self.sale(day, Decimal('100000'), Decimal('80000'), channel='GrabFood')
        self.sale(self.start - timedelta(days=1), Decimal('999999'))  # before the books start
        Expense.objects.create(date=day, category='other', description='Gas', amount=Decimal('50000'), created_by=self.owner)
        FinanceEntry.objects.create(date=day, kind='capital', account='bank', amount=Decimal('1000000'))
        FinanceEntry.objects.create(date=day, kind='prive', account='cash', amount=Decimal('100000'))
        FinanceEntry.objects.create(date=day, kind='asset', account='bank', amount=Decimal('2500000'))
        FinanceEntry.objects.create(date=day, kind='to_bank', account='cash', amount=Decimal('200000'))
        FinanceEntry.objects.create(date=day, kind='debt_pay', account='bank', amount=Decimal('500000'))
        sheet = position(self.today)
        self.assertEqual(sheet['cash'], Decimal('1000000') + 300000 - 50000 - 100000 - 200000)
        self.assertEqual(sheet['bank'], Decimal('5000000') + 200000 + 80000 + 1000000 - 2500000 + 200000 - 500000)
        self.assertEqual(sheet['equipment'], Decimal('10500000'))
        self.assertEqual(sheet['debts'], Decimal('1500000'))
        self.assertEqual(sheet['profit'], Decimal('300000') + 200000 + 80000 - 50000)
        self.assertTrue(sheet['balanced'])
        flow = cash_flow(self.start, self.today)
        self.assertEqual(flow['begin'], Decimal('6000000'))
        self.assertEqual(flow['finish'], sheet['cash'] + sheet['bank'])

    def test_kasbon_and_salary(self):
        self.open_books(salaries_from='bank')
        e = Employee.objects.create(branch=self.branch, employee_code='NR1', full_name='Budi', position='Crew',
                                    hire_date=date(2024, 1, 1), base_salary=Decimal('3000000'))
        Kasbon.objects.create(employee=e, date=self.start + timedelta(days=1), amount=Decimal('400000'))
        sheet = position(self.today)
        self.assertEqual(sheet['receivable'], Decimal('400000'))
        self.assertEqual(sheet['bank'], Decimal('4600000'))
        self.assertTrue(sheet['balanced'])
        day = self.start + timedelta(days=2)
        slip = Payroll.objects.create(employee=e, start_date=day, end_date=day, month=day.month, year=day.year,
                                      kasbon_deduction=Decimal('150000'))
        PayrollPayment.objects.create(payroll=slip, paid_date=day, amount=Decimal('100000'), employee_name='Budi',
                                      period_label='x', created_by=self.owner)
        sheet = position(self.today)
        self.assertEqual(sheet['receivable'], Decimal('250000'))
        self.assertEqual(sheet['bank'], Decimal('4500000'))
        self.assertEqual(sheet['profit'], Decimal('-250000'))  # salary cost 100.000 paid + 150.000 from kasbon
        self.assertTrue(sheet['balanced'])

    def test_adjust_to_counted_cash(self):
        self.open_books()
        self.client.post(reverse('balance_sheet'), {'kind': 'adjust', 'date': self.today.isoformat(), 'account': 'cash',
                                                    'amount': '900000', 'note': 'hitung laci'})
        entry = FinanceEntry.objects.get()
        self.assertEqual(entry.amount, Decimal('-100000'))
        sheet = position(self.today)
        self.assertEqual(sheet['cash'], Decimal('900000'))
        self.assertTrue(sheet['balanced'])

    def test_entry_validation_and_void(self):
        self.open_books()
        self.client.post(reverse('balance_sheet'), {'kind': 'prive', 'date': (self.start - timedelta(days=1)).isoformat(), 'account': 'cash', 'amount': '1000'})
        self.client.post(reverse('balance_sheet'), {'kind': 'prive', 'date': self.today.isoformat(), 'account': 'cash', 'amount': '0'})
        self.assertFalse(FinanceEntry.objects.exists())
        self.client.post(reverse('balance_sheet'), {'kind': 'prive', 'date': self.today.isoformat(), 'account': 'cash', 'amount': '1000'})
        entry = FinanceEntry.objects.get()
        self.client.post(reverse('finance_entry_void', args=[entry.pk]), {'reason': 'salah'})
        entry.refresh_from_db(); self.assertTrue(entry.voided)
        self.assertEqual(position(self.today)['cash'], Decimal('1000000'))
