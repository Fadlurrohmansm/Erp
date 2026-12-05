from datetime import date, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone

from tenancy.models import Branch
from core.models import Attendance, Employee, LeaveRequest
from core.portal_models import EmployeePortalAccount


class LeaveTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.first()
        self.e = Employee.objects.create(branch=self.branch, employee_code='LV1', full_name='Rina', position='Crew',
                                         hire_date=date(2024, 1, 1), base_salary=Decimal('3000000'))
        User = get_user_model()
        self.owner = User.objects.create_superuser('owner-leave', password='testing')
        self.client.force_login(self.owner)
        staff = User.objects.create_user('rina', password='testing')
        EmployeePortalAccount.objects.create(user=staff, employee=self.e)
        self.staff = Client()
        self.staff.force_login(staff)
        self.today = timezone.localdate()

    def ask(self, kind='leave', start=None, end=None, reason='Acara keluarga'):
        start = start or self.today + timedelta(days=2)
        end = end or start
        return self.staff.post(reverse('employee_portal:leave_request'), {
            'kind': kind, 'start_date': start.isoformat(), 'end_date': end.isoformat(), 'reason': reason})

    def test_employee_requests_from_portal_and_sees_status(self):
        with patch('core.attendance_notifications.send_owner_push') as push:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.ask()
        self.assertEqual(response.status_code, 302)
        req = LeaveRequest.objects.get()
        self.assertEqual((req.employee, req.kind, req.status), (self.e, 'leave', 'pending'))
        self.assertEqual(push.call_count, 1)
        self.assertIn('/libur/', push.call_args[0][0])
        home = self.staff.get(reverse('employee_portal:home'))
        self.assertContains(home, 'Menunggu')
        self.assertContains(home, 'Kirim pengajuan')

    def test_portal_cannot_open_owner_schedule(self):
        self.assertRedirects(self.staff.get(reverse('day_off_schedule')), reverse('employee_portal:home'), fetch_redirect_response=False)

    def test_bad_ranges_rejected(self):
        self.ask(start=self.today + timedelta(days=5), end=self.today + timedelta(days=3))
        self.ask(start=self.today - timedelta(days=30))
        self.ask(start=self.today, end=self.today + timedelta(days=40))
        self.assertFalse(LeaveRequest.objects.exists())

    def test_overlap_rejected(self):
        self.ask(start=self.today + timedelta(days=2), end=self.today + timedelta(days=4))
        self.ask(start=self.today + timedelta(days=4), end=self.today + timedelta(days=6))
        self.assertEqual(LeaveRequest.objects.count(), 1)

    def test_owner_approves_and_days_land_in_attendance(self):
        start = self.today + timedelta(days=2)
        self.ask(kind='sick', start=start, end=start + timedelta(days=2))
        req = LeaveRequest.objects.get()
        page = self.client.get(reverse('day_off_schedule'))
        self.assertContains(page, 'Menunggu persetujuan')
        self.assertContains(page, 'Rina')
        self.client.post(reverse('leave_decide', args=[req.pk]), {'action': 'approve'})
        req.refresh_from_db()
        self.assertEqual(req.status, 'approved')
        self.assertEqual(req.decided_by, self.owner)
        days = list(Attendance.objects.filter(employee=self.e).order_by('date').values_list('date', 'status'))
        self.assertEqual(days, [(start + timedelta(days=i), 'sick') for i in range(3)])

    def test_checked_in_day_is_not_overwritten(self):
        start = self.today + timedelta(days=1)
        Attendance.objects.create(employee=self.e, date=start, status='present', check_in=time(8, 0))
        self.ask(kind='leave', start=start, end=start + timedelta(days=1))
        req = LeaveRequest.objects.get()
        response = self.client.post(reverse('leave_decide', args=[req.pk]), {'action': 'approve'}, follow=True)
        self.assertContains(response, 'dilewati')
        self.assertEqual(Attendance.objects.get(employee=self.e, date=start).status, 'present')
        self.assertEqual(Attendance.objects.get(employee=self.e, date=start + timedelta(days=1)).status, 'leave')

    def test_reject_and_cancel_write_nothing(self):
        self.ask()
        req = LeaveRequest.objects.get()
        self.client.post(reverse('leave_decide', args=[req.pk]), {'action': 'reject'})
        req.refresh_from_db(); self.assertEqual(req.status, 'rejected')
        self.ask(start=self.today + timedelta(days=10))
        other = LeaveRequest.objects.get(status='pending')
        self.staff.post(reverse('employee_portal:leave_cancel', args=[other.pk]))
        other.refresh_from_db(); self.assertEqual(other.status, 'cancelled')
        self.assertFalse(Attendance.objects.exists())

    def test_owner_toggles_day_off_in_schedule(self):
        day = self.today + timedelta(days=3)
        url = reverse('day_off_toggle')
        self.client.post(url, {'employee': self.e.pk, 'date': day.isoformat()})
        record = Attendance.objects.get(employee=self.e, date=day)
        self.assertEqual(record.status, 'off')
        page = self.client.get(reverse('day_off_schedule') + '?minggu=' + day.isoformat())
        self.assertContains(page, 'Batalkan libur Rina')
        self.assertContains(self.staff.get(reverse('employee_portal:home')), 'Jadwal libur 2 minggu ke depan')
        self.client.post(url, {'employee': self.e.pk, 'date': day.isoformat()})
        self.assertFalse(Attendance.objects.filter(employee=self.e, date=day).exists())

    def test_toggle_never_removes_a_check_in(self):
        day = self.today
        Attendance.objects.create(employee=self.e, date=day, status='present', check_in=time(8, 0))
        self.client.post(reverse('day_off_toggle'), {'employee': self.e.pk, 'date': day.isoformat()})
        self.assertEqual(Attendance.objects.get(employee=self.e, date=day).status, 'present')

    def test_sidebar_badge_counts_pending(self):
        self.ask()
        self.assertContains(self.client.get(reverse('kasbon_list')), '1 pengajuan menunggu')
