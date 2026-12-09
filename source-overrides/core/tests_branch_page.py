from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from tenancy.models import Branch
from core.models import Employee
from operations.models import Channel, Product, Sale


class BranchPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('owner', password='OwnerFixture!942')
        self.client.force_login(self.user)
        self.main = Branch.objects.order_by('pk').first()
        self.second = Branch.objects.create(name='Cibubur')
        today = timezone.localdate()
        for branch, amount in [(self.main, '300000'), (self.second, '150000')]:
            channel = Channel._base_manager.create(branch=branch, name=f'Kanal {branch.pk}')
            Sale._base_manager.create(branch=branch, channel=channel, channel_name='Offline', date=today,
                                      created_by=self.user, subtotal=Decimal(amount), net_revenue=Decimal(amount))
        old = Channel._base_manager.create(branch=self.second, name='Lama')
        Sale._base_manager.create(branch=self.second, channel=old, channel_name='Lama', date=today.replace(day=1) - timedelta(days=1),
                                  created_by=self.user, subtotal=Decimal('999000'), net_revenue=Decimal('999000'))
        Sale._base_manager.create(branch=self.second, channel=old, channel_name='Lama', date=today, status='void',
                                  created_by=self.user, subtotal=Decimal('50000'), net_revenue=Decimal('50000'))
        Employee._base_manager.create(branch=self.second, employee_code='CB1', full_name='Rina', position='Crew',
                                      hire_date=date(2024, 1, 1), base_salary=Decimal('3000000'))
        Product._base_manager.create(branch=self.second, name='Seblak', price=Decimal('15000'))
        Product._base_manager.create(branch=self.second, name='Lama', price=Decimal('15000'), active=False)

    def test_each_branch_shows_its_own_month(self):
        page = self.client.get(reverse('branch_list'))
        branches = {b.name: b for b in page.context['branch_list']}
        second = branches['Cibubur']
        self.assertEqual(second.month_revenue, Decimal('150000'))
        self.assertEqual((second.staff_count, second.menu_count, second.bar), (1, 1, 50))
        self.assertEqual(branches[self.main.name].bar, 100)
        self.assertContains(page, 'Rp450.000')
        self.assertContains(page, 'Buka cabang ini', count=1)

    def test_create_and_rename_use_the_new_form(self):
        page = self.client.get(reverse('branch_create'))
        self.assertTemplateUsed(page, 'core/branch_form.html')
        self.assertContains(page, 'Mulai kosong')
        page = self.client.post(reverse('branch_edit', args=[self.second.pk]), {'name': self.main.name})
        self.assertContains(page, 'Nama cabang sudah digunakan')
        self.assertContains(page, 'Cibubur')
