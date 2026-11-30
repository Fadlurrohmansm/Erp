from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('operations', '0019_monthly_menu_sales')]

    operations = [
        migrations.RunSQL(
            "ALTER TABLE operations_monthlymenusale ADD COLUMN is_partial boolean NOT NULL DEFAULT false",
            "ALTER TABLE operations_monthlymenusale DROP COLUMN is_partial",
        ),
    ]
