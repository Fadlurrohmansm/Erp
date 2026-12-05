"""Kasbon: money lent to employees ahead of salary, paid back through "Potong kasbon" on each payroll."""
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import KasbonForm
from .models import Employee, Kasbon, Payroll


def balances(exclude_payroll=None):
    """Employee id -> what is still owed, for the active branch."""
    lent = dict(Kasbon.objects.filter(voided=False).order_by().values('employee').annotate(t=Sum('amount')).values_list('employee', 't'))
    paid = Payroll.objects.filter(kasbon_deduction__gt=0)
    if exclude_payroll is not None and exclude_payroll.pk:
        paid = paid.exclude(pk=exclude_payroll.pk)
    repaid = dict(paid.order_by().values('employee').annotate(t=Sum('kasbon_deduction')).values_list('employee', 't'))
    return {pk: amount - (repaid.get(pk) or Decimal(0)) for pk, amount in lent.items()}


def _summary():
    lent = dict(Kasbon.objects.filter(voided=False).order_by().values('employee').annotate(t=Sum('amount')).values_list('employee', 't'))
    repaid = dict(Payroll.objects.filter(kasbon_deduction__gt=0).order_by().values('employee').annotate(t=Sum('kasbon_deduction')).values_list('employee', 't'))
    people = Employee.objects.filter(pk__in=set(lent) | set(repaid)).order_by('full_name')
    rows = []
    for person in people:
        given = lent.get(person.pk) or Decimal(0)
        back = repaid.get(person.pk) or Decimal(0)
        owed = given - back
        rows.append({'employee': person, 'lent': given, 'repaid': back, 'owed': owed,
                     'repaid_share': int(back * 100 / given) if given > 0 else 100})
    rows.sort(key=lambda r: (r['owed'] <= 0, -r['owed'], r['employee'].full_name))
    return rows


def _history():
    entries = [{'kind': 'lent', 'date': k.date, 'employee': k.employee, 'amount': k.amount, 'note': k.note, 'kasbon': k}
               for k in Kasbon.objects.select_related('employee')[:200]]
    entries += [{'kind': 'repaid', 'date': p.period_bounds[1], 'employee': p.employee, 'amount': p.kasbon_deduction,
                 'note': 'Potong gaji ' + p.period_label, 'payroll': p}
                for p in Payroll.objects.filter(kasbon_deduction__gt=0).select_related('employee')[:200]]
    entries.sort(key=lambda e: e['date'], reverse=True)
    return entries[:200]


@login_required(login_url='login')
def kasbon_list(request):
    form = KasbonForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        kasbon = form.save(commit=False)
        kasbon.created_by = request.user
        kasbon.save()
        messages.success(request, 'Kasbon ' + kasbon.employee.full_name + ' tercatat.')
        return redirect('kasbon_list')
    rows = _summary()
    owed = [r for r in rows if r['owed'] > 0]
    return render(request, 'core/kasbon.html', {
        'form': form, 'rows': rows, 'history': _history(),
        'total_owed': sum((r['owed'] for r in owed), Decimal(0)),
        'owing_count': len(owed),
        'total_repaid': sum((r['repaid'] for r in rows), Decimal(0)),
        'open_form': request.method == 'POST' or 'baru' in request.GET,
    })


@login_required(login_url='login')
@require_POST
def kasbon_void(request, kasbon_id):
    kasbon = get_object_or_404(Kasbon, pk=kasbon_id)
    reason = (request.POST.get('reason') or '').strip()[:200]
    if kasbon.voided:
        return redirect('kasbon_list')
    if not reason:
        messages.error(request, 'Tulis alasan pembatalan kasbon.')
        return redirect('kasbon_list')
    with transaction.atomic():
        from .models import kasbon_balance
        if kasbon_balance(kasbon.employee) - kasbon.amount < 0:
            messages.error(request, 'Kasbon ini sudah ikut dipotong dari gaji. Kurangi dulu potongan kasbon di payroll terkait.')
            return redirect('kasbon_list')
        kasbon.voided = True
        kasbon.void_reason = reason
        kasbon.save(update_fields=['voided', 'void_reason'])
    messages.success(request, 'Kasbon dibatalkan.')
    return redirect('kasbon_list')
