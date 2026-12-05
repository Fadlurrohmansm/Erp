"""Owner page for the "absen & mulai shift" reminder of the selected branch."""
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone

from .attendance_notifications import push_configured
from .opening_reminders import remind, window
from .reminder_models import OpeningReminder, OpeningReminderLog

DAY_NAMES = ['Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu', 'Minggu']
CHOICES = [(0, 'Mati'), (15, '15 menit sebelum'), (30, '30 menit sebelum'), (45, '45 menit sebelum'),
           (60, '1 jam sebelum'), (90, '1,5 jam sebelum'), (120, '2 jam sebelum')]


class ReminderForm(forms.ModelForm):
    class Meta:
        model = OpeningReminder
        fields = ['minutes_before']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['minutes_before'].widget = forms.RadioSelect(choices=CHOICES)
        self.fields['minutes_before'].label = 'Kirim pengingat'


@login_required(login_url='login')
def reminder_settings(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden('Hanya owner yang dapat mengatur pengingat.')
    branch = request.branch
    setting = OpeningReminder.objects.filter(branch=branch).first() or OpeningReminder(branch=branch)
    if request.method == 'POST' and request.POST.get('action') == 'test':
        now = timezone.now()
        span = window(branch, timezone.localdate(), setting.minutes_before or OpeningReminder.DEFAULT_MINUTES)
        opens = span[1] if span else now
        sent, _ = remind(branch, now, opens, test=True)
        OpeningReminderLog.objects.create(branch=branch, date=timezone.localdate(), pos_devices=sent, test=True)
        if sent:
            messages.success(request, f'Pengingat uji terkirim ke {sent} HP kasir.')
        else:
            messages.error(request, 'Belum ada HP kasir yang mengaktifkan pengingat. Aktifkan di Sayank POS: Pengaturan › Sinkron ERP.')
        return redirect('opening_reminder')
    form = ReminderForm(request.POST or None, instance=setting)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Pengingat disimpan.' if form.instance.minutes_before else 'Pengingat dimatikan.')
        return redirect('opening_reminder')

    from operations.models import PosDevice, PosPushSubscription
    from .models import Employee
    from .portal_models import AttendancePushSubscription
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    minutes = setting.minutes_before
    week = []
    for i, name in enumerate(DAY_NAMES):
        day = monday + timedelta(days=i)
        cutoff = branch.punctuality_cutoff_for(day)
        span = window(branch, day, minutes) if minutes else None
        week.append({'name': name, 'cutoff': cutoff, 'send': timezone.localtime(span[0]) if span else None, 'today': day == today})
    devices = list(PosDevice.objects.filter(branch=branch, active=True).order_by('code'))
    subscribed = set(PosPushSubscription.objects.filter(device__in=devices).values_list('device_id', flat=True))
    staff = Employee._base_manager.filter(branch=branch, status='active').select_related('portal_account')
    users = [e.portal_account.user_id for e in staff if getattr(e, 'portal_account', None)]
    phones = AttendancePushSubscription.objects.filter(user_id__in=users).values('user_id').distinct().count()
    return render(request, 'core/opening_reminder.html', {
        'form': form, 'week': week, 'minutes': minutes,
        'devices': [{'device': d, 'on': d.pk in subscribed} for d in devices],
        'staff_count': len(staff), 'portal_count': len(users), 'phone_count': phones,
        'logs': OpeningReminderLog.objects.filter(branch=branch).order_by('-sent_at')[:7],
        'push_ready': push_configured(),
    })
