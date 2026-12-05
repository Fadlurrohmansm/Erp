import base64
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from tenancy.models import Branch
from tenancy.scope import current_branch
from core.models import Attendance, Employee
from core.opening_reminders import send_due, window
from core.portal_models import AttendancePushSubscription, EmployeePortalAccount
from core.reminder_models import OpeningReminder, OpeningReminderLog
from operations.models import PosDevice, PosEvent, PosPushSubscription
from operations.pos_api import new_token

PUSH = dict(ERP_PUSH_PUBLIC_KEY='public', ERP_PUSH_PRIVATE_KEY='private', ERP_PUSH_SUBJECT='https://erp.example.com')
KEYS = {'p256dh': base64.urlsafe_b64encode(b'\x04' + b'1' * 64).decode(), 'auth': base64.urlsafe_b64encode(b'2' * 16).decode()}


def at(day, hh, mm):
    return timezone.make_aware(datetime.combine(day, time(hh, mm)))


@override_settings(**PUSH)
class OpeningReminderTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.first()
        self.branch.punctuality_cutoff = time(10, 0)
        self.branch.save()
        self.ctx = current_branch.set(self.branch.pk)
        User = get_user_model()
        self.owner = User.objects.create_superuser('owner-rem', password='testing')
        self.day = timezone.localdate()
        self.rina = Employee.objects.create(branch=self.branch, employee_code='R1', full_name='Rina Wulandari', position='Crew',
                                            hire_date=date(2024, 1, 1), base_salary=Decimal('3000000'))
        self.agus = Employee.objects.create(branch=self.branch, employee_code='R2', full_name='Agus', position='Kasir',
                                            hire_date=date(2024, 1, 1), base_salary=Decimal('3000000'))
        self.rina_user = User.objects.create_user('rina-rem', password='testing')
        EmployeePortalAccount.objects.create(user=self.rina_user, employee=self.rina)
        AttendancePushSubscription.objects.create(user=self.rina_user, endpoint='https://fcm.googleapis.com/fcm/send/rina', **KEYS)
        token, digest, hint = new_token()
        self.token = token
        self.device = PosDevice.objects.create(branch=self.branch, code='SS1', token_hash=digest, token_hint=hint, created_by=self.owner)
        PosPushSubscription.objects.create(device=self.device, endpoint='https://fcm.googleapis.com/fcm/send/pos', **KEYS)

    def tearDown(self):
        current_branch.reset(self.ctx)

    def run_at(self, hh, mm):
        with patch('pywebpush.webpush') as webpush:
            send_due(at(self.day, hh, mm))
        return [(c.kwargs['subscription_info']['endpoint'].rsplit('/', 1)[1], json.loads(c.kwargs['data'])) for c in webpush.call_args_list]

    def test_window_follows_batas_hadir_and_setting(self):
        start, opens = window(self.branch, self.day)
        self.assertEqual((timezone.localtime(start).time(), timezone.localtime(opens).time()), (time(9, 30), time(10, 0)))
        OpeningReminder.objects.create(branch=self.branch, minutes_before=60)
        self.assertEqual(timezone.localtime(window(self.branch, self.day)[0]).time(), time(9, 0))
        OpeningReminder.objects.filter(branch=self.branch).update(minutes_before=0)
        self.assertIsNone(window(self.branch, self.day))

    def test_sends_once_inside_the_window(self):
        self.assertEqual(self.run_at(9, 29), [])
        sent = self.run_at(9, 31)
        self.assertEqual(sorted(e for e, _ in sent), ['pos', 'rina'])
        pos = dict(sent)['pos']
        self.assertEqual((pos['kind'], pos['title']), ('opening', 'Toko buka 10.00'))
        self.assertIn('mulai shift', pos['body'])
        self.assertIn('Rina', dict(sent)['rina']['body'])
        self.assertEqual(self.run_at(9, 40), [])
        log = OpeningReminderLog.objects.get()
        self.assertEqual((log.pos_devices, log.employees), (1, 1))

    def test_nothing_after_opening_or_when_off(self):
        self.assertEqual(self.run_at(10, 0), [])
        OpeningReminder.objects.create(branch=self.branch, minutes_before=0)
        self.assertEqual(self.run_at(9, 45), [])
        self.assertFalse(OpeningReminderLog.objects.exists())

    def test_employees_with_attendance_are_skipped(self):
        Attendance.objects.create(employee=self.rina, branch=self.branch, work_branch=self.branch, date=self.day, status='off')
        self.assertEqual([e for e, _ in self.run_at(9, 45)], ['pos'])

    def test_running_shift_with_everyone_in_skips_pos(self):
        PosEvent.objects.create(device=self.device, idempotency_key='s1', type='shift.opened', status='done',
                                occurred_at=at(self.day, 9, 0))
        for e in (self.rina, self.agus):
            Attendance.objects.create(employee=e, branch=self.branch, work_branch=self.branch, date=self.day,
                                      status='present', check_in=time(9, 10))
        self.assertEqual(self.run_at(9, 45), [])

    def test_running_shift_names_who_is_missing(self):
        PosEvent.objects.create(device=self.device, idempotency_key='s1', type='shift.opened', status='done',
                                occurred_at=at(self.day, 9, 0))
        pos = dict(self.run_at(9, 45))['pos']
        self.assertEqual(pos['title'], '2 karyawan belum absen')

    def test_pos_device_subscribes_and_ping_shares_key(self):
        auth = {'HTTP_AUTHORIZATION': f'Bearer {self.token}'}
        self.assertEqual(self.client.get(reverse('api_pos_ping'), **auth).json()['pushKey'], 'public')
        url = reverse('api_pos_push')
        body = {'endpoint': 'https://fcm.googleapis.com/fcm/send/new', 'keys': KEYS}
        self.assertEqual(self.client.post(url, json.dumps(body), content_type='application/json').status_code, 401)
        self.assertEqual(self.client.post(url, json.dumps({**body, 'endpoint': 'https://evil.example/x'}), content_type='application/json', **auth).status_code, 400)
        self.assertEqual(self.client.post(url, json.dumps(body), content_type='application/json', **auth).json()['subscribed'], True)
        self.assertEqual(PosPushSubscription.objects.filter(device=self.device).count(), 2)
        self.client.post(url, json.dumps({'endpoint': body['endpoint'], 'remove': True}), content_type='application/json', **auth)
        self.assertEqual(PosPushSubscription.objects.filter(device=self.device).count(), 1)

    def test_employee_subscribes_from_portal(self):
        AttendancePushSubscription.objects.all().delete()
        staff = Client(enforce_csrf_checks=True)
        staff.force_login(self.rina_user)
        home = staff.get(reverse('employee_portal:home'))
        self.assertContains(home, 'Pengingat absen')
        token = staff.cookies['csrftoken'].value
        url = reverse('employee_portal:push')
        body = {'endpoint': 'https://fcm.googleapis.com/fcm/send/phone', 'keys': KEYS}
        self.assertEqual(staff.post(url, json.dumps(body), content_type='application/json').status_code, 403)
        self.assertEqual(staff.post(url, json.dumps(body), content_type='application/json', HTTP_X_CSRFTOKEN=token).status_code, 200)
        self.assertEqual(AttendancePushSubscription.objects.get().user, self.rina_user)
        worker = staff.get(reverse('employee_portal:service_worker')).content.decode()
        self.assertIn("data.kind !== 'opening'", worker)

    def test_owner_page_saves_and_sends_test(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse('opening_reminder'))
        self.assertContains(page, 'Pengingat buka toko')
        self.assertContains(page, '09.30')
        self.client.post(reverse('opening_reminder'), {'minutes_before': 60, '_branch_id': self.branch.pk})
        self.assertEqual(OpeningReminder.objects.get(branch=self.branch).minutes_before, 60)
        with patch('pywebpush.webpush') as webpush:
            self.client.post(reverse('opening_reminder'), {'action': 'test', '_branch_id': self.branch.pk})
        self.assertEqual([c.kwargs['subscription_info']['endpoint'] for c in webpush.call_args_list], ['https://fcm.googleapis.com/fcm/send/pos'])
        self.assertTrue(OpeningReminderLog.objects.get().test)
        staff = Client()
        staff.force_login(self.rina_user)
        self.assertNotEqual(staff.get(reverse('opening_reminder')).status_code, 200)
