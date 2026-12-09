"""Neraca & arus kas pages: opening balances, capital/prive/asset entries, and the two reports."""
from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from .balance_sheet import cash_flow, opening, position
from .models import FinanceEntry, OpeningBalance

from core.money import use_money_inputs

ZERO = Decimal('0')
DATE = forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d')


class OpeningBalanceForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        use_money_inputs(self)

    class Meta:
        model = OpeningBalance
        fields = ['start_date', 'cash', 'bank', 'equipment', 'other_assets', 'debts', 'expenses_from', 'salaries_from']
        widgets = {'start_date': DATE}
        help_texts = {
            'start_date': 'Saldo di bawah adalah keadaan pagi hari tanggal ini, sebelum ada penjualan.',
            'equipment': 'Perkiraan nilai sekarang: kompor, freezer, etalase, motor usaha, dan sejenisnya.',
            'debts': 'Pinjaman atau tagihan pemasok yang belum dibayar.',
        }


class FinanceEntryForm(forms.ModelForm):
    class Meta:
        model = FinanceEntry
        fields = ['kind', 'date', 'account', 'amount', 'note']
        widgets = {'date': DATE, 'note': forms.TextInput(attrs={'placeholder': 'Contoh: beli freezer'})}
        labels = {'amount': 'Nominal'}

    def __init__(self, *args, opening=None, **kwargs):
        self.opening = opening
        super().__init__(*args, **kwargs)
        use_money_inputs(self)
        self.fields['amount'].help_text = 'Untuk Sesuaikan saldo: isi saldo sebenarnya hasil hitung kas / mutasi bank.'

    def clean(self):
        data = super().clean()
        day, amount, kind = data.get('date'), data.get('amount'), data.get('kind')
        if day and self.opening and day < self.opening.start_date:
            self.add_error('date', 'Tanggal sebelum mulai pembukuan.')
        if day and day > timezone.localdate():
            self.add_error('date', 'Tanggal tidak boleh di masa depan.')
        if amount is not None and (amount < 0 or (amount == 0 and kind != 'adjust')):
            self.add_error('amount', 'Nominal harus lebih dari 0.')
        return data


def _as_of(request, ob):
    day = parse_date(request.GET.get('tanggal') or '') or timezone.localdate()
    return max(day, ob.start_date)


@login_required
def balance_sheet(request):
    ob = opening()
    if ob is None:
        return redirect('opening_balance')
    day = _as_of(request, ob)
    form = FinanceEntryForm(request.POST or None, opening=ob, initial={'date': timezone.localdate()})
    if request.method == 'POST' and form.is_valid():
        entry = form.save(commit=False)
        entry.created_by = request.user
        if entry.kind == 'adjust':
            now = position(entry.date, ob)
            entry.amount = entry.amount - now[entry.account]
            if entry.amount == 0:
                messages.info(request, 'Saldo sudah sama, tidak ada yang disesuaikan.')
                return redirect('balance_sheet')
        if entry.kind in ('to_bank', 'to_cash'):
            entry.account = 'cash' if entry.kind == 'to_bank' else 'bank'
        entry.save()
        messages.success(request, entry.get_kind_display() + ' tercatat.')
        return redirect('balance_sheet')
    sheet = position(day, ob)
    flow = cash_flow(day.replace(day=1), day, ob)
    return render(request, 'operations/balance_sheet.html', {
        'sheet': sheet, 'flow': flow, 'form': form, 'day': day, 'ob': ob,
        'entries': FinanceEntry.objects.select_related('created_by')[:30],
        'today': timezone.localdate(),
    })


@login_required
def opening_balance(request):
    ob = opening()
    form = OpeningBalanceForm(request.POST or None, instance=ob, initial=None if ob else {'start_date': timezone.localdate().replace(day=1)})
    if request.method == 'POST' and form.is_valid():
        saved = form.save(commit=False)
        if FinanceEntry.objects.filter(voided=False, date__lt=saved.start_date).exists():
            form.add_error('start_date', 'Ada catatan modal/aset sebelum tanggal ini. Batalkan dulu catatan itu.')
        else:
            saved.save()
            messages.success(request, 'Saldo awal disimpan.')
            return redirect('balance_sheet')
    return render(request, 'operations/opening_balance.html', {'form': form, 'ob': ob})


@login_required
@require_POST
def entry_void(request, entry_id):
    entry = get_object_or_404(FinanceEntry, pk=entry_id, voided=False)
    reason = (request.POST.get('reason') or '').strip()[:200]
    if not reason:
        messages.error(request, 'Tulis alasan pembatalan.')
    else:
        entry.voided, entry.void_reason = True, reason
        entry.save(update_fields=['voided', 'void_reason'])
        messages.success(request, 'Catatan dibatalkan.')
    return redirect('balance_sheet')
