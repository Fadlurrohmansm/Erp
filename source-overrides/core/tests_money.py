from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from core.money import MoneyInput, grouped, plain_number, use_money_inputs


class AmountForm(forms.Form):
    price = forms.DecimalField(max_digits=14, decimal_places=2, min_value=0)
    rate = forms.DecimalField(max_digits=5, decimal_places=2)  # a percentage: stays a number box
    quantity = forms.DecimalField(max_digits=12, decimal_places=3)  # kg, litres: stays a number box
    rounding = forms.IntegerField(label='Kelipatan pembulatan harga (Rp)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        use_money_inputs(self)


class MoneyInputTests(SimpleTestCase):
    def test_plain_number_reads_grouped_and_plain_amounts(self):
        for typed, plain in [('100.000', '100000'), ('Rp 1.250.000', '1250000'), ('1.250.000,50', '1250000.50'),
                             ('100000', '100000'), ('15000.00', '15000.00'), ('12,5', '12.5'), ('', ''),
                             ('abc', 'abc')]:
            self.assertEqual(plain_number(typed), plain, typed)

    def test_grouped_shows_dots_and_hides_zero_cents(self):
        self.assertEqual(grouped(Decimal('125000.00')), '125.000')
        self.assertEqual(grouped(Decimal('1250000.5')), '1.250.000,50')
        self.assertEqual(grouped(0), '0')
        self.assertEqual(grouped(None), '')

    def test_only_rupiah_fields_get_the_rupiah_box(self):
        form = AmountForm()
        self.assertIsInstance(form.fields['price'].widget, MoneyInput)
        self.assertIsInstance(form.fields['rounding'].widget, MoneyInput)
        self.assertNotIsInstance(form.fields['rate'].widget, MoneyInput)
        self.assertNotIsInstance(form.fields['quantity'].widget, MoneyInput)
        html = str(AmountForm(initial={'price': Decimal('150000.00')})['price'])
        self.assertIn('Rp</span>', html)
        self.assertIn('value="150.000"', html)
        self.assertIn('inputmode="numeric"', html)

    def test_grouped_amount_is_saved_as_the_number(self):
        form = AmountForm({'price': '1.500.000', 'rate': '12.5', 'quantity': '1.250', 'rounding': '1.000'})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['price'], Decimal('1500000'))
        self.assertEqual(form.cleaned_data['rounding'], 1000)
        # dots in other number fields keep their meaning: 1.250 kg is one and a quarter
        self.assertEqual(form.cleaned_data['quantity'], Decimal('1.250'))


class SettingsPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('owner', 'o@example.test', 'pass-for-tests-only')
        self.client.force_login(self.user)

    def test_pos_import_rules_are_gone_from_the_page(self):
        response = self.client.get(reverse('business_settings'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Impor POS')
        self.assertNotContains(response, 'name="import_hpp_rate"')
        self.assertNotContains(response, 'name="pos_count_mode"')
