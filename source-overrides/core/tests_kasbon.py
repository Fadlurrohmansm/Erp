from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from tenancy.models import Branch
from core.models import Employee, Kasbon, Payroll, kasbon_balance


class KasbonTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.first()
        self.e = Employee.objects.create(branch=self.branch, employee_code='KSB', full_name='Sari', position='Crew',
                                         hire_date=date(2024, 1, 1), base_salary=Decimal('3000000'))
        self.client.force_login(get_user_model().objects.create_user('kasbon', password='testing'))

    def lend(self, amount, when='2026-10-05', note='Keperluan keluarga'):
        return self.client.post(reverse('kasbon_list'), {'employee': self.e.pk, 'date': when, 'amount': amount, 'note': note})

    def payroll(self, cut, month=10):
        return self.client.post(reverse('payroll_create'), {
            'employee': self.e.pk, 'period_type': 'monthly', 'month': month, 'year': 2026,
            'kasbon_deduction': cut, 'manual_deduction': 0,
            'extras-TOTAL_FORMS': '0', 'extras-INITIAL_FORMS': '0'})

    def test_record_kasbon_and_show_balance(self):
        self.assertEqual(self.lend('500000').status_code, 302)
        kasbon = Kasbon.objects.get()
        self.assertEqual(kasbon.amount, Decimal('500000'))
        self.assertEqual(kasbon_balance(self.e), Decimal('500000'))
        page = self.client.get(reverse('kasbon_list'))
        self.assertContains(page, 'Rp500.000')
        self.assertContains(page, 'Sari')

    def test_zero_or_negative_kasbon_rejected(self):
        self.assertEqual(self.lend('0').status_code, 200)
        self.assertEqual(self.lend('-5').status_code, 200)
        self.assertFalse(Kasbon.objects.exists())

    def test_payroll_deducts_what_the_owner_types(self):
        self.lend('500000')
        self.assertEqual(self.payroll('200000').status_code, 302)
        slip = Payroll.objects.get()
        self.assertEqual(slip.kasbon_deduction, Decimal('200000'))
        self.assertEqual(slip.salary_cost - slip.net_salary, Decimal('200000'))
        self.assertEqual(kasbon_balance(self.e), Decimal('300000'))
        preview = self.client.get(reverse('payroll_preview', args=[slip.pk]))
        self.assertContains(preview, 'Potong kasbon')
        self.assertContains(preview, 'Sisa kasbon Rp300.000')

    def test_cannot_deduct_more_than_owed(self):
        self.lend('100000')
        response = self.payroll('150000')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Melebihi sisa kasbon Rp100.000')
        self.assertFalse(Payroll.objects.exists())

    def test_no_kasbon_means_no_deduction(self):
        self.assertEqual(self.payroll('1000').status_code, 200)
        self.assertEqual(self.payroll('0').status_code, 302)

    def test_payroll_form_lists_balance_for_the_picker(self):
        self.lend('250000')
        page = self.client.get(reverse('payroll_create'))
        self.assertContains(page, 'kasbon-owed-data')
        self.assertContains(page, '250000')

    def test_deleting_payroll_restores_balance(self):
        self.lend('400000')
        self.payroll('400000')
        self.assertEqual(kasbon_balance(self.e), 0)
        Payroll.objects.get().delete()
        self.assertEqual(kasbon_balance(self.e), Decimal('400000'))

    def test_void_needs_reason_and_is_blocked_once_repaid(self):
        self.lend('300000')
        kasbon = Kasbon.objects.get()
        self.client.post(reverse('kasbon_void', args=[kasbon.pk]), {'reason': ''})
        kasbon.refresh_from_db(); self.assertFalse(kasbon.voided)
        self.payroll('100000')
        self.client.post(reverse('kasbon_void', args=[kasbon.pk]), {'reason': 'salah input'})
        kasbon.refresh_from_db(); self.assertFalse(kasbon.voided)
        Payroll.objects.get().delete()
        self.client.post(reverse('kasbon_void', args=[kasbon.pk]), {'reason': 'salah input'})
        kasbon.refresh_from_db(); self.assertTrue(kasbon.voided)
        self.assertEqual(kasbon_balance(self.e), 0)

    def test_shared_employee_kasbon_stays_in_home_branch(self):
        other = Branch.objects.create(name='Cabang Dua')
        session = self.client.session; session['branch_id'] = other.pk; session.save()
        response = self.client.post(reverse('kasbon_list'), {'employee': self.e.pk, 'date': '2026-10-05', 'amount': '1000', '_branch_id': other.pk})
        self.assertFalse(Kasbon.objects.exists())
        self.assertEqual(response.status_code, 200)
