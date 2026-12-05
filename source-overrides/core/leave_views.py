"""Days off and izin/sakit/cuti.

Working hours are the same for everyone, so the schedule only says who is off on which day. A day off is an
attendance row with status "off"; an approved request writes "off", "leave" or "sick" rows. Payroll, the
portal and the attendance pages already read those rows, so nothing else needs to know about schedules.
"""
import json
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from .models import Attendance, Employee
from .leave_models import LeaveRequest

DAY_NAMES = ['Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab', 'Min']
MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des']
AWAY = ('off', 'leave', 'sick', 'absent')


class LeaveRequestForm(forms.ModelForm):
    class Meta:
        model = LeaveRequest
        fields = ['kind', 'start_date', 'end_date', 'reason']
        widgets = {'start_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
                   'end_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
                   'reason': forms.TextInput(attrs={'placeholder': 'Contoh: acara keluarga'})}

    def __init__(self, *args, employee=None, **kwargs):
        self.employee = employee
        super().__init__(*args, **kwargs)
        self.fields['kind'].widget = forms.RadioSelect(choices=LeaveRequest.KIND_CHOICES)
        today = timezone.localdate()
        self.initial.setdefault('start_date', today)
        self.initial.setdefault('end_date', today)

    def clean(self):
        data = super().clean()
        start, end = data.get('start_date'), data.get('end_date')
        if not start or not end:
            return data
        today = timezone.localdate()
        if end < start:
            raise forms.ValidationError('Tanggal selesai sebelum tanggal mulai.')
        if (end - start).days > 30:
            raise forms.ValidationError('Maksimal 31 hari dalam satu pengajuan.')
        if start < today - timedelta(days=7):
            raise forms.ValidationError('Pengajuan paling lama untuk 7 hari ke belakang.')
        if end > today + timedelta(days=180):
            raise forms.ValidationError('Pengajuan paling jauh 6 bulan ke depan.')
        if self.employee and start < self.employee.hire_date:
            raise forms.ValidationError('Tanggal sebelum mulai bekerja.')
        if self.employee and LeaveRequest._base_manager.filter(
                employee=self.employee, status__in=('pending', 'approved'),
                start_date__lte=end, end_date__gte=start).exists():
            raise forms.ValidationError('Sudah ada pengajuan di tanggal yang sama.')
        return data


def _checked_in(record):
    return bool(record.check_in or getattr(record, 'portal_check_in', None))


def apply_leave(req):
    """Write the approved days into attendance. Days already checked in are left alone and returned."""
    skipped = []
    records = {r.date: r for r in Attendance._base_manager.filter(employee=req.employee, date__range=(req.start_date, req.end_date)).select_related('portal_check_in')}
    note = (req.get_kind_display() + ' disetujui' + (': ' + req.reason if req.reason else ''))[:255]
    for day in req.dates():
        if day < req.employee.hire_date:
            continue
        record = records.get(day)
        if record is None:
            Attendance(employee=req.employee, branch_id=req.employee.branch_id, work_branch_id=req.employee.branch_id,
                       date=day, status=req.kind, punctual=False, notes=note).save()
        elif _checked_in(record):
            skipped.append(day)
        else:
            record.status, record.punctual, record.notes = req.kind, False, note
            record.save(update_fields=['status', 'punctual', 'notes'])
    return skipped


def _monday(value):
    day = parse_date(value or '') or timezone.localdate()
    return day - timedelta(days=day.weekday())


def pending_requests():
    return LeaveRequest.objects.filter(status='pending').select_related('employee').order_by('start_date', 'pk')


@login_required(login_url='login')
def schedule(request):
    monday = _monday(request.GET.get('minggu'))
    days = [monday + timedelta(days=i) for i in range(7)]
    today = timezone.localdate()
    people = list(Employee.objects.filter(status='active').order_by('full_name'))
    records = {}
    for r in Attendance._base_manager.filter(employee__in=people, date__range=(days[0], days[-1])).select_related('portal_check_in'):
        records[(r.employee_id, r.date)] = r
    rows = []
    for person in people:
        cells = []
        for day in days:
            r = records.get((person.pk, day))
            state = 'before' if day < person.hire_date else (r.status if r else ('none' if day >= today else 'blank'))
            if state == 'late':
                state = 'present'
            cells.append({'day': day, 'state': state, 'label': r.get_status_display() if r else '',
                          'toggle': state in ('none', 'blank') or (state == 'off' and not _checked_in(r)),
                          'today': day == today})
        rows.append({'employee': person, 'cells': cells})
    columns = []
    for i, day in enumerate(days):
        working = [p for p in people if p.hire_date <= day]
        away = sum(1 for row in rows if row['cells'][i]['state'] in AWAY)
        columns.append({'day': day, 'name': DAY_NAMES[i], 'today': day == today, 'in': len(working) - away, 'off': away})
    recent = LeaveRequest.objects.exclude(status='pending').select_related('employee', 'decided_by')[:20]
    return render(request, 'core/day_off.html', {
        'rows': rows, 'columns': columns, 'pending': pending_requests(), 'recent': recent,
        'week_label': f"{days[0].day} {MONTHS[days[0].month - 1]} – {days[-1].day} {MONTHS[days[-1].month - 1]} {days[-1].year}",
        'prev_week': (monday - timedelta(days=7)).isoformat(), 'next_week': (monday + timedelta(days=7)).isoformat(),
        'this_week': monday == _monday(None), 'monday': monday.isoformat(),
    })


@login_required(login_url='login')
@require_POST
def toggle_day_off(request):
    back = reverse('day_off_schedule') + '?minggu=' + (request.POST.get('minggu') or '')
    employee = get_object_or_404(Employee, pk=request.POST.get('employee'))
    day = parse_date(request.POST.get('date') or '')
    if not day or day < employee.hire_date:
        messages.error(request, 'Tanggal tidak valid untuk karyawan ini.')
        return redirect(back)
    with transaction.atomic():
        Employee._base_manager.select_for_update().filter(pk=employee.pk).first()
        record = Attendance._base_manager.filter(employee=employee, date=day).select_related('portal_check_in').first()
        if record is None:
            Attendance(employee=employee, branch_id=employee.branch_id, work_branch_id=employee.branch_id,
                       date=day, status='off', punctual=False, notes='Jadwal libur').save()
        elif record.status == 'off' and not _checked_in(record):
            record.delete()
        else:
            messages.error(request, employee.full_name + ' sudah punya catatan ' + record.get_status_display().lower() + ' di tanggal ini. Ubah lewat Absensi.')
    return redirect(back + '#jadwal')


@login_required(login_url='login')
@require_POST
def decide(request, request_id):
    req = get_object_or_404(LeaveRequest.objects.select_related('employee'), pk=request_id)
    back = reverse('day_off_schedule') + '?minggu=' + _monday(req.start_date.isoformat()).isoformat()
    if req.status != 'pending':
        messages.info(request, 'Pengajuan ini sudah diputuskan.')
        return redirect(back)
    action = request.POST.get('action')
    with transaction.atomic():
        Employee._base_manager.select_for_update().filter(pk=req.employee_id).first()
        req.decided_by, req.decided_at = request.user, timezone.now()
        req.decision_note = (request.POST.get('note') or '').strip()[:200]
        if action == 'approve':
            req.status = 'approved'
            skipped = apply_leave(req)
            req.save()
            text = req.get_kind_display() + ' ' + req.employee.full_name + ' disetujui dan masuk ke absensi.'
            if skipped:
                text += ' ' + ', '.join(f'{d:%d/%m}' for d in skipped) + ' dilewati karena sudah absen masuk.'
            messages.success(request, text)
        elif action == 'reject':
            req.status = 'rejected'
            req.save()
            messages.success(request, 'Pengajuan ' + req.employee.full_name + ' ditolak.')
    return redirect(back)


# Employee portal

def portal_context(employee):
    today = timezone.localdate()
    upcoming = LeaveRequest._base_manager.filter(employee=employee).filter(end_date__gte=today - timedelta(days=30))[:8]
    off_days = list(Attendance._base_manager.filter(employee=employee, date__range=(today, today + timedelta(days=13)), status='off').values_list('date', flat=True))
    return {'leave_requests': upcoming, 'upcoming_off': off_days}


@login_required(login_url='employee_portal:login')
@require_POST
def portal_request(request):
    account = request.portal_account
    if not account:
        return redirect('employee_portal:login')
    employee = account.employee
    form = LeaveRequestForm(request.POST, employee=employee)
    if form.is_valid():
        req = form.save(commit=False)
        req.employee = employee
        req.save()
        from .attendance_notifications import send_owner_push
        payload = json.dumps({'kind': 'leave', 'title': (employee.full_name + ' mengajukan ' + req.get_kind_display().lower())[:90],
                              'body': f'{req.start_date:%d/%m}' + (f' – {req.end_date:%d/%m}' if req.days > 1 else '') + (' · ' + req.reason if req.reason else ''),
                              'tag': f'leave-{req.pk}', 'path': '/libur/'})
        transaction.on_commit(lambda: send_owner_push(payload), robust=True)
        messages.success(request, 'Pengajuan terkirim. Owner akan menyetujui atau menolak.')
    else:
        errors = [e for errs in form.errors.values() for e in errs]
        messages.error(request, errors[0] if errors else 'Periksa kembali pengajuan.')
    return redirect(reverse('employee_portal:home') + '#izin')


@login_required(login_url='employee_portal:login')
@require_POST
def portal_cancel(request, request_id):
    account = request.portal_account
    if not account:
        return redirect('employee_portal:login')
    updated = LeaveRequest._base_manager.filter(pk=request_id, employee=account.employee, status='pending').update(status='cancelled')
    if updated:
        messages.success(request, 'Pengajuan dibatalkan.')
    return redirect(reverse('employee_portal:home') + '#izin')
