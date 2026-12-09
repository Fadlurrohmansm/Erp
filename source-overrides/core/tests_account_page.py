from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from tenancy.models import Branch
from core.models import Employee
from core.portal_models import EmployeePortalAccount


class AccountPageTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.admin = users.create_superuser('owner', password='OwnerFixture!942', first_name='Owner')
        self.ops = users.create_user('kasir', password='OpsFixture!942', first_name='Kasir Pagi')
        self.gone = users.create_user('lama', password='OldFixture!942', is_active=False)
        crew = users.create_user('sari', password='CrewFixture!942', first_name='Sari')
        employee = Employee.objects.create(
            branch=Branch.objects.first(), employee_code='ACP', full_name='Sari', position='Crew',
            hire_date=date(2024, 1, 1), base_salary=Decimal('3000000'),
        )
        EmployeePortalAccount.objects.create(user=crew, employee=employee)
        self.client.force_login(self.admin)

    def test_list_marks_each_kind_of_account(self):
        page = self.client.get(reverse('account_settings'))
        self.assertContains(page, 'ac-pill is-admin')
        self.assertContains(page, 'ac-pill is-ops')
        self.assertContains(page, 'ac-pill is-portal')
        self.assertContains(page, 'ac-pill is-off')
        self.assertContains(page, '4 akun, 3 bisa masuk')
        self.assertContains(page, '1 karyawan punya akun absen')
        kinds = [a.kind for a in page.context['accounts']]
        self.assertEqual(kinds, ['admin', 'ops', 'portal', 'off'])

    def test_failed_create_keeps_the_list_and_shows_indonesian_errors(self):
        page = self.client.post(reverse('account_create'), {'username': 'baru', 'password1': '123', 'password2': '123'})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(len(page.context['accounts']), 4)
        self.assertContains(page, 'Kata sandi terlalu pendek')

    def test_operator_sees_own_account_without_the_list(self):
        self.client.force_login(self.ops)
        page = self.client.get(reverse('account_settings'))
        self.assertContains(page, 'Kasir Pagi')
        self.assertContains(page, 'Akun operasional')
        self.assertNotContains(page, 'id="daftar-akun"')

    def test_password_page_has_show_toggles(self):
        page = self.client.get(reverse('account_password_change'))
        self.assertTemplateUsed(page, 'core/account_password.html')
        self.assertContains(page, 'Password sekarang')
        self.assertContains(page, 'data-ac-eye', count=3)

    def test_username_page_shows_the_current_name_after_a_clash(self):
        page = self.client.post(reverse('account_username_change', args=[self.ops.pk]), {'username': 'owner'})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '@kasir')
        self.ops.refresh_from_db()
        self.assertEqual(self.ops.username, 'kasir')
