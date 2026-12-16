import logging

from django.core.management.base import BaseCommand

from species.models import AquaristClub
from species.services.bap_totals import recalculate_club_totals

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        'Rebuild the BAP and SMP current-year leaderboard rows and Lifetime totals from approved '
        'submissions, for every BAP club (see species/services/bap_totals.py). Totals are normally '
        'kept current on each change; run this once after deploying that change, or as a safety net. '
        'Closed BAP years keep their final rows. Submissions are never changed.'
    )

    def handle(self, *args, **options):
        total = 0
        for club in AquaristClub.objects.filter(is_bap_club=True):
            count = recalculate_club_totals(club.id)
            total += count
            logger.info('Recalculated BAP/SMP totals for club=%s: %s aquarists', club.name, count)
            self.stdout.write(f'{club.name}: {count} aquarist(s)')
        self.stdout.write(self.style.SUCCESS(f'Recalculated BAP/SMP totals for {total} aquarist(s).'))
