from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('crm', '0020_deal_cost_to_deliver_deal_is_referral_deal_value_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='deal',
            name='send_retry_count',
            field=models.IntegerField(
                default=0,
                help_text='Consecutive failed message sends awaiting retry. Reset on a '
                          'successful send; used to back off then give up gracefully.',
            ),
        ),
    ]
