"""Rupiah inputs: "Rp" in front and dots between thousands (100000 shows as 100.000).

Every form whose fields come through ``use_money_inputs`` gets them (the scoped forms do it for all
of their fields). The browser may send "100.000", "100000" or "100000.00"; the widget turns all of
them back into a plain number before the field validates it.
"""
import re
from decimal import Decimal, InvalidOperation

from django import forms

GROUPED = re.compile(r'^-?\d{1,3}(\.\d{3})+(,\d+)?$')


def plain_number(text):
    """'Rp 1.250.000,50' -> '1250000.50'. Dots before three digits group thousands; one other dot or
    a comma is the decimal mark. Text that is not a number comes back as typed, for the field to reject."""
    raw = str(text).strip()
    value = re.sub(r'(?i)^rp\.?\s*', '', raw).replace(' ', '').replace(' ', '')
    if not value:
        return ''
    if GROUPED.match(value):
        return value.replace('.', '').replace(',', '.')
    if ',' in value and '.' not in value and value.count(',') == 1:
        return value.replace(',', '.')
    return value if re.fullmatch(r'-?\d+(\.\d+)?', value) else raw


def grouped(value):
    """Decimal('125000.00') -> '125.000'; Decimal('12.5') -> '12,50'. Anything else is left as it is."""
    if value in (None, ''):
        return ''
    try:
        number = Decimal(plain_number(value))
    except (InvalidOperation, ValueError):
        return str(value)
    sign = '-' if number < 0 else ''
    whole, _, cents = f'{abs(number):.2f}'.partition('.')
    text = f'{int(whole):,}'.replace(',', '.')
    return f'{sign}{text},{cents}' if cents != '00' else f'{sign}{text}'


class MoneyInput(forms.TextInput):
    template_name = 'core/widgets/money.html'

    def __init__(self, attrs=None):
        base = {'inputmode': 'numeric', 'autocomplete': 'off', 'data-money': ''}
        super().__init__({**base, **(attrs or {})})

    def format_value(self, value):
        return grouped(value) or None

    def value_from_datadict(self, data, files, name):
        value = super().value_from_datadict(data, files, name)
        return plain_number(value) if isinstance(value, str) else value


def is_money(field):
    """Two-decimal amounts (not the 5-digit percentages, not quantities) or a field labelled in Rp."""
    if isinstance(field.widget, forms.HiddenInput):
        return False
    if isinstance(field, forms.DecimalField):
        return field.decimal_places == 2 and (field.max_digits or 0) >= 10
    return isinstance(field, forms.IntegerField) and '(Rp)' in str(field.label or '')


def use_money_inputs(form):
    for field in form.fields.values():
        if is_money(field) and not isinstance(field.widget, MoneyInput):
            keep = {k: v for k, v in field.widget.attrs.items() if k not in ('step', 'min', 'max', 'type')}
            field.widget = MoneyInput(keep)
    return form
