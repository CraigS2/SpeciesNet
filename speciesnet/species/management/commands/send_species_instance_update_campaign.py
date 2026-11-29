"""
Management command: send_species_instance_update_campaign

Sends an Aquarist Species update campaign (Site1 only) - the same thing the
staff tools page and the scheduled run_species_instance_update_campaign task do.

Usage examples:
  python manage.py send_species_instance_update_campaign --dry-run
  python manage.py send_species_instance_update_campaign --email me@example.com --dry-run
  python manage.py send_species_instance_update_campaign --email me@example.com --message "Test run"
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from species.services import species_instance_update_service as service


class Command(BaseCommand):
    help = 'Email aquarists whose Aquarist Species are due for review (Site1 only)'

    def add_arguments(self, parser):
        parser.add_argument('--email', action='append', default=None,
                            help='Limit to this aquarist email (repeatable); they must still be due')
        parser.add_argument('--message', default='', help='Optional message included in every email')
        parser.add_argument('--dry-run', action='store_true', help='Show the plan without sending anything')

    def handle(self, *args, **options):
        if getattr(settings, 'SITE_ID', 1) != 1:
            raise CommandError('send_species_instance_update_campaign only runs on Site1 (SITE_ID=1).')

        if options['dry_run']:
            plan = service.plan_campaign(emails=options['email'])
        else:
            plan = service.send_campaign(message=options['message'], label='command', emails=options['email'])
        self.stdout.write(
            f"{'[DRY-RUN] ' if options['dry_run'] else ''}Species update campaign {plan.get('campaign_id', '')}: "
            f"{plan['recipient_count']} recipient(s), {plan['instance_count']} aquarist species ({plan['due_count']} due); "
            f"interval {plan['interval_days']} days, cutoff {plan['cutoff']:%Y-%m-%d}. Skipped: {plan['skipped']}"
        )
        for recipient in plan['recipients']:
            self.stdout.write(f"  {recipient['aquarist_name']} <{recipient['to_email']}>: "
                              f"{len(recipient['instances'])} species ({recipient['due_count']} due)")
        if plan['unmatched_emails']:
            self.stdout.write(f"  Not emailed (unknown, nothing due, or skipped): {', '.join(plan['unmatched_emails'])}")
