""""Absen & mulai shift" reminders before the shop opens.

The branch's batas hadir for the day is the opening time. N minutes before it (OpeningReminder, default 30)
the Sayank POS phones of that branch get one push, and every employee of the branch who has no attendance
row yet gets one on the phone they enabled in the employee portal. A log row per branch per day makes it
safe to call send_due() every minute from any number of processes.
"""
import json
import logging
import threading
import time as clock
from datetime import datetime, timedelta

from django.db import IntegrityError, close_old_connections, transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)


def minutes_for(branch):
    from .reminder_models import OpeningReminder
    setting = OpeningReminder.objects.filter(branch=branch).first()
    return setting.minutes_before if setting else OpeningReminder.DEFAULT_MINUTES


def window(branch, day, minutes=None):
    """(send at, opening time) as aware datetimes for that day, or None when there is no batas hadir or it is off."""
    minutes = minutes_for(branch) if minutes is None else minutes
    cutoff = branch.punctuality_cutoff_for(day)
    if not cutoff or not minutes:
        return None
    opens = timezone.make_aware(datetime.combine(day, cutoff))
    return opens - timedelta(minutes=minutes), opens


def shift_running(branch, now):
    from operations.models import PosEvent
    last = (PosEvent.objects.filter(device__branch=branch, status='done', type__in=('shift.opened', 'shift.closed'),
                                    occurred_at__gte=now - timedelta(hours=20))
            .order_by('-occurred_at', '-pk').values_list('type', flat=True).first())
    return last == 'shift.opened'


def employees_not_in(branch, day):
    from .models import Attendance, Employee
    taken = Attendance._base_manager.filter(date=day).values('employee_id')
    return list(Employee._base_manager.filter(branch=branch, status='active', hire_date__lte=day)
                .exclude(pk__in=taken).select_related('portal_account').order_by('full_name'))


def pos_message(branch, opens, waiting, running):
    hour = f'{opens:%H.%M}'
    if running:
        if not waiting:
            return None
        return {'title': f'{len(waiting)} karyawan belum absen', 'body': f'Toko buka {hour}. Absen masuk lewat Sayank POS.'}
    return {'title': f'Toko buka {hour}', 'body': 'Saatnya absen masuk dan mulai shift di Sayank POS.'}


def remind(branch, now, opens, test=False):
    """Send the reminder for one branch. Returns (POS phones reached, employees reached)."""
    from operations.models import PosPushSubscription
    from .attendance_notifications import push_to
    from .portal_models import AttendancePushSubscription

    day = timezone.localtime(now).date()
    waiting = employees_not_in(branch, day)
    pos_sent = 0
    message = pos_message(branch, timezone.localtime(opens), waiting, shift_running(branch, now))
    if message or test:
        message = message or {'title': f'Toko buka {timezone.localtime(opens):%H.%M}', 'body': 'Saatnya absen masuk dan mulai shift di Sayank POS.'}
        payload = json.dumps({'kind': 'opening', **message, 'tag': f'opening-{branch.pk}-{day}', 'path': '/'})
        pos_sent = push_to(PosPushSubscription.objects.filter(device__branch=branch, device__active=True), payload, ttl=1800)
    people = 0
    if test:
        return pos_sent, people
    home = reverse('employee_portal:home')
    for employee in waiting:
        account = getattr(employee, 'portal_account', None)
        if account is None:
            continue
        first = employee.full_name.split()[0] if employee.full_name.strip() else ''
        payload = json.dumps({'kind': 'opening', 'title': f'Batas hadir {timezone.localtime(opens):%H.%M}',
                              'body': f'Halo {first}, jangan lupa absen masuk hari ini.' if first else 'Jangan lupa absen masuk hari ini.',
                              'tag': f'opening-{day}', 'path': home})
        if push_to(AttendancePushSubscription.objects.filter(user_id=account.user_id, user__is_active=True), payload, ttl=1800):
            people += 1
    return pos_sent, people


def send_due(now=None):
    """Send every reminder whose window is open right now. Safe to call often."""
    from tenancy.models import Branch
    from .reminder_models import OpeningReminderLog
    now = now or timezone.now()
    day = timezone.localtime(now).date()
    for branch in Branch.objects.all():
        span = window(branch, day)
        if not span or not (span[0] <= now < span[1]):
            continue
        try:
            with transaction.atomic():
                log = OpeningReminderLog.objects.create(branch=branch, date=day)
        except IntegrityError:
            continue
        try:
            log.pos_devices, log.employees = remind(branch, now, span[1])
            log.save(update_fields=['pos_devices', 'employees'])
        except Exception:
            logger.exception('Opening reminder failed for branch %s', branch.pk)


_started = False


def start_loop():
    """Check once a minute in a background thread of the web process (gunicorn imports config.wsgi)."""
    global _started
    if _started:
        return
    _started = True

    def run():
        while True:
            clock.sleep(60 - clock.time() % 60 + 2)
            close_old_connections()
            try:
                send_due()
            except Exception:
                logger.exception('Opening reminder loop')
            finally:
                close_old_connections()

    threading.Thread(target=run, name='opening-reminders', daemon=True).start()
