from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('linkedin', '0015_actionlog_effort_seconds'),
    ]

    operations = [
        migrations.AddField(
            model_name='linkedinprofile',
            name='connect_restricted_until',
            field=models.DateTimeField(
                null=True,
                blank=True,
                help_text="LinkedIn's weekly invitation cap is active until this time. "
                          "Set when the 'weekly connection limit' popup is seen; connect "
                          "planning is paused while it is in the future.",
            ),
        ),
    ]
