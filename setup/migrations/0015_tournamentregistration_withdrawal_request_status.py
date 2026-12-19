from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("setup", "0014_alter_tournamentregistration_payment_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournamentregistration",
            name="withdrawal_request_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("requested", "Withdrawal requested"),
                    ("declined", "Withdrawal request declined"),
                ],
                max_length=10,
            ),
        ),
    ]
