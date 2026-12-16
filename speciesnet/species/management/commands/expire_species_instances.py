"""
Management command: expire_species_instances

Marks kept Aquarist Species as no longer kept when their owner didn't answer
two update requests, the newer at least 30 days old (Site1 only) - the same
thing the nightly expire_species_instances_task does. Each owner gets one notice.

Usage examples:
  python manage.py expire_species_instances --dry-run
  python manage.py expire_species_instances
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from species.services.species_instance_update_service import expire_unconfirmed


class Command(BaseCommand):
    help = 'Mark Aquarist Species no longer kept after two unanswered update requests (Site1 only)'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Report what would change without writing or emailing')

    def handle(self, *args, **options):
        if getattr(settings, 'SITE_ID', 1) != 1:
            raise CommandError('expire_species_instances only runs on Site1 (SITE_ID=1).')
        result = expire_unconfirmed(dry_run=options['dry_run'])
        prefix = '[DRY-RUN] ' if options['dry_run'] else ''
        self.stdout.write(f"{prefix}Expired {len(result['expired'])} aquarist species for {len(result['by_user'])} aquarist(s); "
                          f"{result['notices']} notice(s) sent")
        for instances in result['by_user'].values():
            user = instances[0].user
            self.stdout.write(f"  {user.username} <{user.email}>: " + ', '.join(f'{si.name} ({si.id})' for si in instances))
