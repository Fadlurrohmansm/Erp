from decimal import Decimal

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count, Exists, F, Max, OuterRef, Q, Sum
from django.db.models.functions import Lower, Trim
from django.shortcuts import render
from django.utils import timezone

from .models import Channel, POSCostImport, Product, Sale, SaleItem


KINDS = dict(Product._meta.get_field('sales_kind').choices)


class MenuSalesFilters(forms.Form):
    start = forms.DateField(label='Dari tanggal', widget=forms.DateInput(attrs={'type': 'date'}))
    end = forms.DateField(label='Sampai tanggal', widget=forms.DateInput(attrs={'type': 'date'}))
    channel = forms.ChoiceField(label='Kanal', required=False)
    kind = forms.ChoiceField(
        label='Jenis item', required=False,
        choices=[('', 'Semua jenis'), *KINDS.items()],
    )
    q = forms.CharField(label='Cari menu', required=False, max_length=100)
    sort = forms.ChoiceField(
        label='Urutkan', required=False,
        choices=[('quantity', 'Unit terbanyak'), ('amount', 'Nominal tertinggi'), ('name', 'Nama A–Z')],
    )

    def __init__(self, *args, channels, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['channel'].choices = [('', 'Semua kanal'), *channels]

    def clean(self):
        values = super().clean()
        start, end = values.get('start'), values.get('end')
        if start and end and start > end:
            self.add_error('end', 'Tanggal akhir harus sama dengan atau setelah tanggal mulai.')
        return values


def monthly_menu_sales(branch_id, channel_id, start, end):
    with connection.cursor() as cursor:
        if 'operations_monthlymenusale' not in connection.introspection.table_names(cursor):
            return []
        cursor.execute(
            """
            SELECT c.id, c.name, m.period_start, m.period_end,
                   m.product_name, m.sales_kind, m.quantity, m.amount, m.is_partial
              FROM operations_monthlymenusale m
              JOIN operations_channel c ON c.id = m.channel_id
             WHERE c.branch_id = %s AND m.period_start >= %s AND m.period_end <= %s
            """ + (" AND c.id = %s" if channel_id else ""),
            [branch_id, start, end, *([channel_id] if channel_id else [])],
        )
        return cursor.fetchall()


def collect_menu_sales(sales, branch_id, monthly=()):
    complete_periods = {(row[0], row[2], row[3]) for row in monthly if not row[8]}
    for channel_id, start, end in complete_periods:
        sales = sales.exclude(channel_id=channel_id, date__range=(start, end))

    partial_names = {}
    for channel_id, _, start, end, name, _, _, _, is_partial in monthly:
        if is_partial:
            partial_names.setdefault((channel_id, start, end), set()).add(name.strip().lower())
    items = SaleItem.objects.filter(branch_id=branch_id, sale_id__in=sales.values('pk'))
    # A recap can have both sources. Its explicit item rows take precedence.
    pos_sources = POSCostImport.objects.filter(
        branch_id=branch_id, sale_id__in=sales.values('pk'),
    ).exclude(lines=[]).filter(~Exists(items.filter(sale_id=OuterRef('sale_id'))))
    coverage = sales.annotate(
        has_items=Exists(items.filter(sale_id=OuterRef('pk'))),
        has_pos=Exists(pos_sources.filter(sale_id=OuterRef('pk'))),
    ).aggregate(
        total=Count('pk'),
        missing=Count('pk', filter=Q(has_items=False, has_pos=False)),
        partial=Count('pk', filter=Q(notes__icontains='Menu ShopeeFood parsial')),
    )

    rows = {}

    def add(name, kind, quantity, amount, last_date, channel, monthly=False):
        key = (name.strip().casefold(), kind)
        row = rows.setdefault(key, {
            'name': name.strip(), 'kind': kind, 'kind_label': KINDS[kind],
            'quantity': Decimal(0), 'amount': Decimal(0),
            'priced_quantity': Decimal(0), 'last_date': None,
            'channels': {}, 'has_monthly': False,
        })
        row['quantity'] += quantity
        row['channels'][channel] = row['channels'].get(channel, Decimal(0)) + quantity
        row['has_monthly'] |= monthly
        if last_date and (not row['last_date'] or last_date > row['last_date']):
            row['last_date'] = last_date
        if amount is not None:
            row['amount'] += amount
            row['priced_quantity'] += quantity

    if partial_names:
        items = items.alias(normalized_name=Lower(Trim('product_name')))
        for (channel_id, start, end), names in partial_names.items():
            items = items.exclude(
                sale__channel_id=channel_id, sale__date__range=(start, end), normalized_name__in=names,
            )
    grouped = items.order_by().values('product_name', 'product__sales_kind', 'sale__channel_name').annotate(
        units_sold=Sum('quantity'), amount=Sum(F('quantity') * F('unit_price')),
        last_date=Max('sale__date'),
    )
    for item in grouped:
        add(item['product_name'], item['product__sales_kind'], item['units_sold'],
            item['amount'], item['last_date'], item['sale__channel_name'])
    for lines, sale_date, channel, channel_id in pos_sources.values_list(
        'lines', 'sale__date', 'sale__channel_name', 'sale__channel_id',
    ).iterator():
        for line in lines:
            name = line.get('product_name') or line.get('source_name') or line.get('name')
            if name and not any(
                channel_id == summary_channel and start <= sale_date <= end and name.strip().lower() in names
                for (summary_channel, start, end), names in partial_names.items()
            ):
                # Historical POS snapshots used the same seblak name rule for portions.
                kind = line.get('sales_kind') or ('main' if 'seblak' in name.casefold() else 'addon')
                add(name, kind, Decimal(str(line['quantity'])), None, sale_date, channel)

    for _, channel, _, _, name, kind, quantity, amount, _ in monthly:
        add(name, kind, quantity, Decimal(str(amount)), None, channel, monthly=True)

    for row in rows.values():
        row['channel_breakdown'] = sorted(row['channels'].items())

    return list(rows.values()), coverage


@login_required
def menu_sales(request):
    today = timezone.localdate()
    branch_id = request.branch.pk
    channels = list(Channel.objects.filter(branch_id=branch_id).values_list('pk', 'name'))
    initial = {'start': today.replace(day=1).isoformat(), 'end': today.isoformat(), 'sort': 'quantity'}
    form = MenuSalesFilters({**initial, **request.GET.dict()}, channels=channels)
    if not form.is_valid():
        return render(request, 'operations/menu_sales.html', {'filters': form})

    filters = form.cleaned_data
    sales = Sale.objects.filter(
        branch_id=branch_id, status='posted', date__range=(filters['start'], filters['end']),
    )
    if filters['channel']:
        sales = sales.filter(channel_id=filters['channel'])
    monthly = monthly_menu_sales(branch_id, filters['channel'], filters['start'], filters['end'])
    rows, coverage = collect_menu_sales(sales, branch_id, monthly)
    monthly_periods = sorted({(row[1], row[2], row[3], row[8]) for row in monthly})
    rows = [row for row in rows if not filters['kind'] or row['kind'] == filters['kind']]
    sorted_by_quantity = sorted(rows, key=lambda row: (-row['quantity'], row['name'].casefold()))
    total_units = sum((row['quantity'] for row in rows), Decimal(0))
    top = sorted_by_quantity[:5]
    for row in top:
        row['share'] = round(row['quantity'] * 100 / total_units, 1) if total_units else 0

    query = filters['q'].casefold()
    visible = [row for row in sorted_by_quantity if query in row['name'].casefold()]
    if filters['sort'] == 'amount':
        visible.sort(key=lambda row: (not row['priced_quantity'], -row['amount']))
    elif filters['sort'] == 'name':
        visible.sort(key=lambda row: row['name'].casefold())
    page = Paginator(visible, 20).get_page(request.GET.get('page'))
    return render(request, 'operations/menu_sales.html', {
        'filters': form, 'page': page, 'coverage': coverage, 'monthly_periods': monthly_periods,
        'top': top, 'menu_count': len(rows), 'total_units': total_units,
        'portions': sum(row['quantity'] for row in rows if row['kind'] == 'main'),
        'amount': sum(row['amount'] for row in rows),
        'has_amount': any(row['priced_quantity'] for row in rows),
        'missing_amount': any(row['priced_quantity'] != row['quantity'] for row in rows),
    })
