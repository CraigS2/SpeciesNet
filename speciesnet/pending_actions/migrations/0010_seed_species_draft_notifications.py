from django.db import migrations

# Species Edit Drafts (Site 2): notification ActionTypes. Information only,
# completed as soon as the email is sent. Seeded on both sites; only Site 2 queues them.

ACTION_TYPES = [
    {
        'slug': 'species_draft_saved',
        'display_name': 'Species draft saved (to reviewers)',
        'email_template': 'pending_actions/species_draft_saved_email.html',
    },
    {
        'slug': 'species_draft_decided',
        'display_name': 'Species draft approved or rejected (to editors)',
        'email_template': 'pending_actions/species_draft_decided_email.html',
    },
]


def seed_species_draft_notifications(apps, schema_editor):
    ActionType = apps.get_model('pending_actions', 'ActionType')
    for action_type in ACTION_TYPES:
        ActionType.objects.get_or_create(
            slug=action_type['slug'],
            defaults={
                'display_name': action_type['display_name'],
                'email_template': action_type['email_template'],
                'response_form_class': '',
                'default_ttl_hours': 72,
                'is_active': True,
            },
        )


def unseed_species_draft_notifications(apps, schema_editor):
    ActionType = apps.get_model('pending_actions', 'ActionType')
    ActionType.objects.filter(slug__in=[a['slug'] for a in ACTION_TYPES]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('pending_actions', '0009_seed_species_instance_update'),
    ]

    operations = [
        migrations.RunPython(seed_species_draft_notifications, unseed_species_draft_notifications),
    ]
