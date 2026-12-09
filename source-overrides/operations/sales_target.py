"""Target penjualan: a daily and monthly goal on gross sales (omzet bruto), per branch, with progress."""
import calendar
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import redirect, render
from django.utils import timezone

from .models import Sale, SalesTarget

ZERO = Decimal('0')
MONTHS = ['Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni', 'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember']


def month_label(day):
    return f'{MONTHS[day.month - 1]} {day.year}'


def targets_for(month_start):
    """Daily and monthly target in effect for a month, summed over the branches in view."""
    rows = SalesTarget.objects.filter(month__lte=month_start).order_by('branch_id', '-month')
    seen, daily, monthly = set(), ZERO, ZERO
    days = calendar.monthrange(month_start.year, month_start.month)[1]
    for row in rows:
        if row.branch_id in seen:
            continue
        seen.add(row.branch_id)
        daily += row.daily_target
        monthly += row.monthly_target or row.daily_target * days
    return daily, monthly


def gross(start, end):
    return Sale.objects.filter(date__range=(start, end), status='posted').aggregate(t=Sum('subtotal'))['t'] or ZERO


def _pct(value, goal):
    return float(value / goal * 100) if goal else 0.0


def progress(day, day_gross=None):
    """Progress for the dashboard: the picked day against the daily target, and the month up to that day."""
    first = day.replace(day=1)
    daily, monthly = targets_for(first)
    if not daily and not monthly:
        return None
    days = calendar.monthrange(day.year, day.month)[1]
    today_gross = gross(day, day) if day_gross is None else day_gross
    month_gross = gross(first, day)
    expected = (monthly * day.day / days).quantize(Decimal('1'), ROUND_HALF_UP) if monthly else ZERO
    result = {
        'daily': daily, 'monthly': monthly, 'day_gross': today_gross, 'month_gross': month_gross,
        'day_pct': _pct(today_gross, daily), 'month_pct': _pct(month_gross, monthly),
        'pace_pct': day.day / days * 100, 'expected': expected, 'month_label': MONTHS[day.month - 1],
        'through': day.day, 'days_left': days - day.day,
    }
    result['day_left'] = max(daily - today_gross, ZERO)
    result['month_left'] = max(monthly - month_gross, ZERO)
    result['ahead'] = month_gross - expected
    result['per_day_needed'] = (result['month_left'] / result['days_left']).quantize(Decimal('1'), ROUND_CEILING) if result['days_left'] else ZERO
    result['day_bar'] = min(result['day_pct'], 100)
    result['month_bar'] = min(result['month_pct'], 100)
    return result


class SalesTargetForm(forms.Form):
    month = forms.CharField(label='Bulan', widget=forms.DateInput(attrs={'type': 'month'}))
    daily_target = forms.DecimalField(label='Target harian', min_value=0, max_digits=16, decimal_places=2, required=False)
    monthly_target = forms.DecimalField(label='Target bulanan', min_value=0, max_digits=16, decimal_places=2, required=False,
                                        help_text='Kosongkan untuk memakai target harian × jumlah hari di bulan itu.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core.money import use_money_inputs
        use_money_inputs(self)

    def clean_month(self):
        try:
            year, month = (int(x) for x in self.cleaned_data['month'].split('-'))
            value = date(year, month, 1)
        except (TypeError, ValueError):
            raise forms.ValidationError('Pilih bulan.')
        if not 2020 <= value.year <= 2100:
            raise forms.ValidationError('Tahun harus antara 2020 dan 2100.')
        return value

    def clean(self):
        data = super().clean()
        if not data.get('daily_target') and not data.get('monthly_target'):
            raise forms.ValidationError('Isi target harian atau bulanan.')
        return data


@login_required
def target_settings(request):
    today = timezone.localdate()
    branch = getattr(request, 'branch', None)
    if request.method == 'POST' and branch is None:
        messages.error(request, 'Pilih satu cabang dulu; target diatur per cabang.')
        return redirect('sales_target')
    current = SalesTarget.objects.filter(month__lte=today.replace(day=1)).first()
    initial = {'month': today.strftime('%Y-%m')}
    if current:
        initial.update(daily_target=int(current.daily_target) or None, monthly_target=int(current.monthly_target) or None)
    form = SalesTargetForm(request.POST or None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        SalesTarget.objects.update_or_create(
            branch=branch, month=form.cleaned_data['month'],
            defaults={'daily_target': form.cleaned_data['daily_target'] or ZERO,
                      'monthly_target': form.cleaned_data['monthly_target'] or ZERO})
        messages.success(request, 'Target ' + month_label(form.cleaned_data['month']) + ' disimpan.')
        return redirect('sales_target')
    # The last six months: what was sold against the target in effect.
    first = today.replace(day=1)
    months = []
    for back in range(6):
        y, m = first.year, first.month - back
        while m < 1:
            m += 12; y -= 1
        months.append(date(y, m, 1))
    sold = dict(Sale.objects.filter(status='posted', date__gte=months[-1], date__lte=today)
                .annotate(m=TruncMonth('date')).order_by().values('m').annotate(t=Sum('subtotal')).values_list('m', 't'))
    history = []
    for start in months:
        _, goal = targets_for(start)
        value = sold.get(start) or ZERO
        history.append({'label': month_label(start), 'sold': value, 'goal': goal, 'pct': _pct(value, goal),
                        'bar': min(_pct(value, goal), 100), 'current': start == first})
    return render(request, 'operations/sales_target.html', {
        'form': form, 'history': history, 'progress': progress(today), 'today': today,
        'all_branches': branch is None,
    })
