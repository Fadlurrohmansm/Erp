"""Neraca & arus kas, built from the opening balances plus every money movement the ERP already records.

Cash basis, small-business style: sales receipts (cash, QRIS/transfer, platforms after their fees), expenses,
ingredient purchases, salary payments and kasbon move kas or bank; FinanceEntry rows add capital, prive,
assets, transfers, debt payments and corrections. By construction aset = utang + modal at every date.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum

from .models import Expense, FinanceEntry, OpeningBalance, Sale, StockMovement

ZERO = Decimal('0')


def _sum(qs, field):
    return qs.aggregate(t=Sum(field))['t'] or ZERO


def sales_receipts(start, end):
    """Cash and bank receipts from sales in [start, end]; unclear POS payments count as cash."""
    from .daily_report import channel_key, offline_payments
    sales = list(Sale.objects.select_related('pos_cost_import').filter(date__range=(start, end), status='posted'))
    offline = [s for s in sales if channel_key(s.channel_name) == 'offline']
    buckets, _ = offline_payments(offline)
    unclear = buckets['unknown'] + buckets['mixed']
    pos_bank = sum((v for k, v in buckets.items() if k not in ('cash', 'unknown', 'mixed')), ZERO)
    online = sum((s.net_revenue for s in sales if channel_key(s.channel_name) != 'offline'), ZERO)
    return {'cash': buckets['cash'] + unclear, 'bank': pos_bank + online, 'unclear': unclear}


def receivable_at(day):
    """Kasbon still owed by employees at the end of `day`."""
    from core.models import Kasbon, Payroll
    lent = _sum(Kasbon.objects.filter(voided=False, date__lte=day), 'amount')
    cut = sum((p.kasbon_deduction for p in Payroll.objects.filter(kasbon_deduction__gt=0) if p.period_bounds[1] <= day), ZERO)
    return lent - cut


def flows(start, end, opening):
    """Every movement in [start, end]. Empty when the range is empty."""
    from core.models import PayrollPayment
    f = {k: ZERO for k in ('sales_cash', 'sales_bank', 'unclear', 'expenses', 'purchases', 'salaries', 'kasbon_lent',
                           'kasbon_cut', 'capital', 'prive', 'asset', 'debt_pay', 'adjust_cash', 'adjust_bank',
                           'cash', 'bank')}
    if end < start:
        return f
    sales = sales_receipts(start, end)
    f['sales_cash'], f['sales_bank'], f['unclear'] = sales['cash'], sales['bank'], sales['unclear']
    f['expenses'] = _sum(Expense.objects.filter(date__range=(start, end), voided=False), 'amount')
    f['purchases'] = _sum(StockMovement.objects.filter(date__range=(start, end), kind__in=('purchase', 'purchase_rb')), 'value')
    f['salaries'] = _sum(PayrollPayment.objects.filter(paid_date__range=(start, end), voided=False), 'amount')
    # kasbon: what was lent, and what came back through "Potong kasbon" on payrolls ending in the range
    from core.models import Kasbon, Payroll
    f['kasbon_lent'] = _sum(Kasbon.objects.filter(voided=False, date__range=(start, end)), 'amount')
    f['kasbon_cut'] = sum((p.kasbon_deduction for p in Payroll.objects.filter(kasbon_deduction__gt=0)
                           if start <= p.period_bounds[1] <= end), ZERO)
    cash = f['sales_cash']
    bank = f['sales_bank']
    spend = f['expenses'] + f['purchases']
    people = f['salaries'] + f['kasbon_lent']
    if opening.expenses_from == 'bank':
        bank -= spend
    else:
        cash -= spend
    if opening.salaries_from == 'bank':
        bank -= people
    else:
        cash -= people
    for e in FinanceEntry.objects.filter(voided=False, date__range=(start, end)):
        sign = 1
        if e.kind == 'capital':
            f['capital'] += e.amount
        elif e.kind == 'prive':
            f['prive'] += e.amount; sign = -1
        elif e.kind == 'asset':
            f['asset'] += e.amount; sign = -1
        elif e.kind == 'debt_pay':
            f['debt_pay'] += e.amount; sign = -1
        elif e.kind == 'adjust':
            f['adjust_' + e.account] += e.amount
        elif e.kind == 'to_bank':
            cash -= e.amount; bank += e.amount; continue
        elif e.kind == 'to_cash':
            bank -= e.amount; cash += e.amount; continue
        if e.account == 'bank':
            bank += sign * e.amount
        else:
            cash += sign * e.amount
    f['cash'], f['bank'] = cash, bank
    f['profit'] = (f['sales_cash'] + f['sales_bank'] - f['expenses'] - f['purchases'] - f['salaries'] - f['kasbon_cut']
                   + f['adjust_cash'] + f['adjust_bank'])
    return f


def opening():
    return OpeningBalance.objects.first()


def position(day, ob=None):
    """Neraca at the end of `day`, or None before the books start."""
    ob = ob or opening()
    if ob is None or day < ob.start_date:
        return None
    before = ob.start_date - timedelta(days=1)
    receivable_open = receivable_at(before)
    f = flows(ob.start_date, day, ob)
    cash = ob.cash + f['cash']
    bank = ob.bank + f['bank']
    receivable = receivable_at(day)
    equipment = ob.equipment + f['asset']
    debts = ob.debts - f['debt_pay']
    capital_open = ob.capital + receivable_open
    assets = cash + bank + receivable + equipment + ob.other_assets
    equity = capital_open + f['capital'] - f['prive'] + f['profit']
    return {
        'day': day, 'opening': ob, 'flows': f,
        'cash': cash, 'bank': bank, 'receivable': receivable, 'equipment': equipment, 'other_assets': ob.other_assets,
        'assets': assets, 'debts': debts, 'capital_open': capital_open, 'capital_in': f['capital'], 'prive': f['prive'],
        'profit': f['profit'], 'equity': equity, 'right_total': debts + equity, 'balanced': assets == debts + equity,
    }


def cash_flow(start, end, ob=None):
    """Arus kas for [start, end], kas and bank together (moving money between them is not a flow)."""
    ob = ob or opening()
    if ob is None or end < ob.start_date:
        return None
    start = max(start, ob.start_date)
    before = position(start - timedelta(days=1), ob) if start > ob.start_date else None
    begin = (before['cash'] + before['bank']) if before else ob.cash + ob.bank
    f = flows(start, end, ob)
    operating = [
        ('Penjualan tunai', f['sales_cash']),
        ('Penjualan non-tunai (QRIS, transfer, online bersih)', f['sales_bank']),
        ('Pengeluaran operasional', -f['expenses']),
        ('Pembelian bahan', -f['purchases']),
        ('Gaji dibayar', -f['salaries']),
        ('Kasbon diberikan', -f['kasbon_lent']),
    ]
    if f['adjust_cash'] or f['adjust_bank']:
        operating.append(('Selisih penyesuaian saldo', f['adjust_cash'] + f['adjust_bank']))
    investing = [('Beli peralatan / aset', -f['asset'])]
    financing = [('Tambah modal', f['capital']), ('Prive', -f['prive']), ('Bayar utang', -f['debt_pay'])]
    total = lambda rows: sum((v for _, v in rows), ZERO)
    change = total(operating) + total(investing) + total(financing)
    return {
        'start': start, 'end': end, 'begin': begin, 'change': change, 'finish': begin + change,
        'operating': operating, 'investing': investing, 'financing': financing,
        'operating_total': total(operating), 'investing_total': total(investing), 'financing_total': total(financing),
        'unclear': f['unclear'],
    }
