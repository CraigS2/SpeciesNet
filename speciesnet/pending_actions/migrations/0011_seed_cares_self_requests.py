from django.db import migrations

# CARES Registration Self-Service Update (Site 2): requests from the Registration
# Lookup page. Separate slugs from the admin campaigns, so they never count toward
# expiry or appear in campaign listings. Links live 30 days, like campaign links.

ACTION_TYPES = [
    {
        'slug': 'cares_registration_request_individual',
        'display_name': 'CARES registrations, self-service request (aquarist)',
        'email_template': 'pending_actions/cares_request_individual_email.html',
    },
    {
        'slug': 'cares_registration_request_liaison',
        'display_name': 'CARES registrations, self-service request (club liaison)',
        'email_template': 'pending_actions/cares_request_liaison_email.html',
    },
]


def seed_cares_self_requests(apps, schema_editor):
    ActionType = apps.get_model('pending_actions', 'ActionType')
    for action_type in ACTION_TYPES:
        ActionType.objects.get_or_create(
            slug=action_type['slug'],
            defaults={
                'display_name': action_type['display_name'],
                'email_template': action_type['email_template'],
                'response_form_class': '',
                'default_ttl_hours': 720,
                'is_active': True,
            },
        )


def remove_cares_self_requests(apps, schema_editor):
    ActionType = apps.get_model('pending_actions', 'ActionType')
    ActionType.objects.filter(slug__in=[a['slug'] for a in ACTION_TYPES]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('pending_actions', '0010_seed_species_draft_notifications'),
    ]

    operations = [
        migrations.RunPython(seed_cares_self_requests, remove_cares_self_requests),
    ]
