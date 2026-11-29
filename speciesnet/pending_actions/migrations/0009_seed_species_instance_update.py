from django.db import migrations

# Aquarist Species periodic update (Site 1): 2 ActionTypes plus 2 django_celery_beat
# schedule rows, both seeded DISABLED. Turn a schedule on in Django admin
# (Periodic tasks -> tick Enabled); Beat uses DatabaseScheduler, so no deploy is needed.
# Seeded on both sites like 0008; the tasks check SITE_ID themselves.

ACTION_TYPES = [
    {
        'slug': 'species_instance_update',
        'display_name': 'Aquarist Species update request',
        'email_template': 'pending_actions/species_instance_update_email.html',
        'default_ttl_hours': 720,
    },
    {
        'slug': 'species_instance_expired_notice',
        'display_name': 'Aquarist Species marked no longer kept (notice)',
        'email_template': 'pending_actions/species_instance_expired_email.html',
        'default_ttl_hours': 72,
    },
]

# Campaign on the 1st of every month (each run only emails aquarists newly due),
# expiry nightly after the CARES expire/close run.
PERIODIC_TASKS = [
    {
        'name': 'Aquarist Species update campaign (monthly)',
        'task': 'pending_actions.tasks.run_species_instance_update_campaign',
        'kwargs': '{}',
        'crontab': {'minute': '0', 'hour': '9', 'day_of_month': '1', 'month_of_year': '*', 'day_of_week': '*'},
    },
    {
        'name': 'Aquarist Species: expire unconfirmed (nightly)',
        'task': 'pending_actions.tasks.expire_species_instances_task',
        'kwargs': '{}',
        'crontab': {'minute': '0', 'hour': '5', 'day_of_month': '*', 'month_of_year': '*', 'day_of_week': '*'},
    },
]


def seed_species_instance_update(apps, schema_editor):
    ActionType = apps.get_model('pending_actions', 'ActionType')
    for action_type in ACTION_TYPES:
        ActionType.objects.get_or_create(
            slug=action_type['slug'],
            defaults={
                'display_name': action_type['display_name'],
                'email_template': action_type['email_template'],
                'response_form_class': '',
                'default_ttl_hours': action_type['default_ttl_hours'],
                'is_active': True,
            },
        )

    CrontabSchedule = apps.get_model('django_celery_beat', 'CrontabSchedule')
    PeriodicTask = apps.get_model('django_celery_beat', 'PeriodicTask')
    for periodic in PERIODIC_TASKS:
        crontab, _ = CrontabSchedule.objects.get_or_create(timezone='UTC', **periodic['crontab'])
        PeriodicTask.objects.get_or_create(
            name=periodic['name'],
            defaults={
                'task': periodic['task'],
                'crontab': crontab,
                'kwargs': periodic['kwargs'],
                'enabled': False,
            },
        )


def remove_species_instance_update(apps, schema_editor):
    ActionType = apps.get_model('pending_actions', 'ActionType')
    ActionType.objects.filter(slug__in=[a['slug'] for a in ACTION_TYPES]).delete()
    PeriodicTask = apps.get_model('django_celery_beat', 'PeriodicTask')
    PeriodicTask.objects.filter(name__in=[p['name'] for p in PERIODIC_TASKS]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('pending_actions', '0008_seed_cares_update'),
        ('django_celery_beat', '0019_alter_periodictasks_options'),
    ]

    operations = [
        migrations.RunPython(seed_species_instance_update, remove_species_instance_update),
    ]
