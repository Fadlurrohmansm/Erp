from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('operations', '0018_hpp_channel_promos_and_variants')]

    operations = [
        migrations.RunSQL(
            """
            CREATE TABLE IF NOT EXISTS operations_monthlymenusale (
                channel_id bigint NOT NULL REFERENCES operations_channel(id) ON DELETE CASCADE,
                period_start date NOT NULL,
                period_end date NOT NULL CHECK (period_end >= period_start),
                product_name varchar(255) NOT NULL,
                sales_kind varchar(16) NOT NULL,
                quantity integer NOT NULL CHECK (quantity > 0),
                amount numeric(14, 2) NOT NULL CHECK (amount >= 0),
                PRIMARY KEY (channel_id, period_start, product_name)
            )
            """,
            "DROP TABLE operations_monthlymenusale",
        ),
    ]
