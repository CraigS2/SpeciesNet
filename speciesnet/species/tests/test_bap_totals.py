"""
Tests for BAP and SMP leaderboard totals ("BAP Leaderboard and SMP — Requirements.md"):
approval through the edit page, totals kept current on change, CARES runs and points,
the auction import's later-year lots, tiers, and the repair command.
"""
import csv
import io
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from species.models import (AquaristClub, AquaristClubMember, BapGenus, BapImportBatch, BapLeaderboard,
                            BapLifetimeTotal, BapSubmission, BapTier, BapYear, SmpLeaderboard, SmpLifetimeTotal,
                            Species, SpeciesInstance, User)
from species.services.bap_service import approve_bap_submission, create_bap_submission
from species.services.bap_totals import refresh_aquarist_totals
from species.views.views_bap_import import WORKING_COLS

APRV, OPEN = BapSubmission.BapSubmissionStatus.APPROVED, BapSubmission.BapSubmissionStatus.OPEN


class BapTotalsTestCase(TestCase):

    def setUp(self):
        today = timezone.localdate()
        self.club = AquaristClub.objects.create(
            name='Club', acronym='CLB', is_bap_club=True, is_smp_club=True, cares_muliplier=2, bap_default_points=10,
            bap_start_date=today - timedelta(days=30), bap_end_date=today + timedelta(days=335))
        self.admin = User.objects.create_user(username='admin', email='admin@x.com', password='pw')
        self.member = User.objects.create_user(username='member', email='member@x.com', password='pw',
                                               first_name='Mem', last_name='Ber')
        AquaristClubMember.objects.create(name='admin', club=self.club, user=self.admin, membership_approved=True,
                                          is_club_admin=True)
        AquaristClubMember.objects.create(name='member', club=self.club, user=self.member, membership_approved=True)
        self.cares = Species.objects.create(name='Genus caresi', category='CIC', render_cares=True)
        self.plain = Species.objects.create(name='Genus plainus', category='CIC')
        BapGenus.objects.create(name='Genus', club=self.club, points=10, example_species=self.cares)
        self.si_cares = SpeciesInstance.objects.create(name='Genus caresi', user=self.member, species=self.cares)
        self.si_plain = SpeciesInstance.objects.create(name='Genus plainus', user=self.member, species=self.plain)
        self.y2024 = self.year(2024, -760, -396, BapYear.Status.CLOSED)
        self.y2025 = self.year(2025, -395, -31, BapYear.Status.CLOSED)
        self.y2026 = self.year(2026, -30, 335, BapYear.Status.OPEN)

    def year(self, label, start, end, status):
        today = timezone.localdate()
        return BapYear.objects.create(club=self.club, name=f'{label} BAP Year', year_label=label, status=status,
                                      start_date=today + timedelta(days=start), end_date=today + timedelta(days=end))

    def submission(self, si, bap_year, points, status=APRV):
        sub = BapSubmission.objects.create(name=f'{si.name} {bap_year.year_label}', aquarist=si.user, club=self.club,
                                           speciesInstance=si, species=si.species, bap_year=bap_year,
                                           year=bap_year.year_label, points=points, status=status)
        refresh_aquarist_totals(si.user_id, self.club.id)
        return sub

    def lifetime(self, model):
        return model.objects.filter(aquarist=self.member, club=self.club).first()

    def edit(self, sub, **data):
        self.client.force_login(self.admin)
        payload = {'status': sub.status, 'year': sub.year, 'points': sub.points}
        payload.update(data)
        return self.client.post(reverse('editBapSubmission', args=[sub.id]), payload)


class EditPageApprovalTests(BapTotalsTestCase):

    def test_approval_on_edit_page_updates_totals(self):
        sub = create_bap_submission(self.si_plain, self.club)
        self.assertEqual(self.edit(sub, status=APRV).status_code, 302)
        sub.refresh_from_db()
        self.assertEqual(sub.status, APRV)
        self.assertEqual(self.lifetime(BapLifetimeTotal).points, 10)
        self.assertEqual(BapLeaderboard.objects.get(aquarist=self.member, bap_year=self.y2026).points, 10)
        self.assertIsNone(self.lifetime(SmpLifetimeTotal))      # not a CARES species

    @patch('species.services.bap_service.send_notes_required_email')
    def test_approval_on_edit_page_still_checks_notes(self, _email):
        self.club.require_spawning_notes = True
        self.club.save(update_fields=['require_spawning_notes'])
        sub = create_bap_submission(self.si_plain, self.club)
        self.edit(sub, status=APRV)
        sub.refresh_from_db()
        self.assertEqual(sub.status, OPEN)
        self.assertIsNone(self.lifetime(BapLifetimeTotal))

    def test_approval_on_edit_page_still_checks_duplicates(self):
        self.submission(self.si_plain, self.y2025, 10)
        second = self.submission(self.si_plain, self.y2026, 10, status=OPEN)
        self.edit(second, status=APRV)
        second.refresh_from_db()
        self.assertEqual(second.status, BapSubmission.BapSubmissionStatus.DUPLICATE)
        self.assertEqual(self.lifetime(BapLifetimeTotal).points, 10)

    def test_points_edit_decline_and_delete_update_totals(self):
        sub = self.submission(self.si_plain, self.y2026, 10)
        self.edit(sub, points=15)
        self.assertEqual(self.lifetime(BapLifetimeTotal).points, 15)
        self.assertEqual(BapLeaderboard.objects.get(aquarist=self.member, bap_year=self.y2026).points, 15)

        sub.refresh_from_db()
        self.edit(sub, status=BapSubmission.BapSubmissionStatus.DECLINED)
        self.assertIsNone(self.lifetime(BapLifetimeTotal))
        self.assertFalse(BapLeaderboard.objects.filter(aquarist=self.member).exists())

        approved = self.submission(self.si_cares, self.y2026, 20)
        self.client.post(reverse('deleteBapSubmission', args=[approved.id]))
        self.assertIsNone(self.lifetime(BapLifetimeTotal))
        self.assertIsNone(self.lifetime(SmpLifetimeTotal))


class CaresRunTests(BapTotalsTestCase):

    def test_award_counts_on_both_boards_later_years_on_smp_only(self):
        self.submission(self.si_cares, self.y2024, 20)
        self.submission(self.si_cares, self.y2025, 10)
        sub = create_bap_submission(self.si_cares, self.club)
        self.assertEqual(sub.points, 10)                     # continues the run: no CARES multiplier
        approve_bap_submission(sub, self.admin)

        bap = self.lifetime(BapLifetimeTotal)
        self.assertEqual((bap.species_count, bap.cares_species_count, bap.points), (1, 1, 20))
        smp = self.lifetime(SmpLifetimeTotal)
        self.assertEqual((smp.species_count, smp.points), (1, 40))
        self.assertEqual(SmpLeaderboard.objects.get(aquarist=self.member, bap_year=self.y2026).points, 10)
        self.assertFalse(BapLeaderboard.objects.filter(aquarist=self.member, bap_year=self.y2026).exists())

    def test_gap_restarts_the_run_with_the_multiplier_and_no_bap_points(self):
        self.submission(self.si_cares, self.y2024, 20)
        sub = create_bap_submission(self.si_cares, self.club)
        self.assertEqual(sub.points, 20)
        approve_bap_submission(sub, self.admin)
        self.assertEqual(self.lifetime(BapLifetimeTotal).points, 20)
        self.assertEqual(self.lifetime(SmpLifetimeTotal).points, 40)

    def test_points_rechecked_at_approval(self):
        self.submission(self.si_cares, self.y2024, 20)
        last_year = self.submission(self.si_cares, self.y2025, 10, status=OPEN)
        sub = create_bap_submission(self.si_cares, self.club)
        self.assertEqual(sub.points, 20)                     # 2025 not approved yet: a restart
        approve_bap_submission(last_year, self.admin)
        approve_bap_submission(sub, self.admin)
        sub.refresh_from_db()
        self.assertEqual(sub.points, 10)
        self.assertIn('Points set to 10 at approval', sub.admin_comments)

    def test_manual_points_are_kept_at_approval(self):
        self.submission(self.si_cares, self.y2025, 20)
        sub = create_bap_submission(self.si_cares, self.club)
        sub.points = 12
        sub.save(update_fields=['points'])
        approve_bap_submission(sub, self.admin)
        sub.refresh_from_db()
        self.assertEqual(sub.points, 12)

    def test_cares_once_per_year_non_cares_once_ever(self):
        self.submission(self.si_cares, self.y2026, 20)
        with self.assertRaises(ValueError):
            create_bap_submission(self.si_cares, self.club)
        self.submission(self.si_plain, self.y2024, 10)
        with self.assertRaises(ValueError):
            create_bap_submission(self.si_plain, self.club)


@patch('species.views.views_bap_import._send_bap_join_invites')
class AuctionImportTests(BapTotalsTestCase):

    def setUp(self):
        super().setUp()
        self.media = override_settings(MEDIA_ROOT=tempfile.mkdtemp())
        self.media.enable()
        self.client.force_login(self.admin)

    def tearDown(self):
        self.media.disable()

    def run_import(self, species_name):
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=WORKING_COLS, extrasaction='ignore')
        writer.writeheader()
        writer.writerow({col: '' for col in WORKING_COLS} | {
            'Lot number': '1', 'Lot': species_name, 'Species name': species_name, 'Seller': 'Mem Ber',
            'Seller email': 'member@x.com', 'Breeder points': 'Yes', 'Account status': 'active'})
        batch = BapImportBatch.objects.create(club=self.club, club_or_auction_name='Auction',
                                              status=BapImportBatch.Status.REVIEW, created_by=self.admin)
        batch.working_csv_file.save(f'working_{batch.pk}.csv', ContentFile(buf.getvalue().encode()), save=True)
        self.client.post(reverse('processBapImport', args=[batch.pk]))

    def test_later_year_lot_creates_this_years_submission_once(self, _invites):
        self.submission(self.si_cares, self.y2025, 20)
        self.run_import('Genus caresi')
        created = BapSubmission.objects.get(aquarist=self.member, year=2026)
        self.assertEqual((created.status, created.points), (OPEN, 10))
        self.assertIn('Lot: Genus caresi', created.admin_comments)

        self.run_import('Genus caresi')                      # a second lot the same year is skipped
        self.assertEqual(BapSubmission.objects.filter(aquarist=self.member, year=2026).count(), 1)

    def test_non_cares_lot_after_approval_is_still_skipped(self, _invites):
        self.submission(self.si_plain, self.y2025, 10)
        self.run_import('Genus plainus')
        self.assertFalse(BapSubmission.objects.filter(aquarist=self.member, year=2026, status=OPEN).exists())


class LeaderboardPageTests(BapTotalsTestCase):

    def test_pages_only_read(self):
        self.submission(self.si_cares, self.y2026, 20)
        self.client.force_login(self.member)
        for name in ('bapLeaderboard', 'smpLeaderboard'):
            with CaptureQueriesContext(connection) as ctx:
                response = self.client.get(reverse(name, args=[self.club.id]))
            self.assertEqual(response.status_code, 200)
            writes = [q['sql'] for q in ctx.captured_queries
                      if q['sql'].split()[0] in ('INSERT', 'UPDATE', 'DELETE') and ('_bap' in q['sql'] or '_smp' in q['sql'])]
            self.assertEqual(writes, [], name)
            self.assertContains(response, 'Mem Ber')

    def test_tier_column_hidden_until_tiers_exist_and_tier_changes_apply(self):
        self.submission(self.si_cares, self.y2026, 20)
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(reverse('bapLeaderboard', args=[self.club.id])), '<th>Tier</th>')

        self.client.post(reverse('createBapTier', args=[self.club.id]),
                         {'program': 'BAP', 'name': 'Bronze', 'threshold_points': 15, 'icon': '', 'sort_order': 1})
        self.assertEqual(self.lifetime(BapLifetimeTotal).current_tier.name, 'Bronze')
        response = self.client.get(reverse('bapLeaderboard', args=[self.club.id]))
        self.assertContains(response, '<th>Tier</th>')
        self.assertContains(response, 'Bronze')

    def test_smp_leaderboard_only_for_smp_clubs(self):
        self.client.force_login(self.member)
        self.assertContains(self.client.get(reverse('aquaristClub', args=[self.club.id])), 'SMP Leaderboard')
        AquaristClub.objects.filter(pk=self.club.pk).update(is_smp_club=False)
        self.assertEqual(self.client.get(reverse('smpLeaderboard', args=[self.club.id])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('aquaristClub', args=[self.club.id])), 'SMP Leaderboard')

    def test_closed_year_rows_are_left_alone(self):
        final = BapLeaderboard.objects.create(name='final', aquarist=self.member, club=self.club, bap_year=self.y2025,
                                              year=2025, points=99, is_final=True)
        self.submission(self.si_plain, self.y2025, 10)
        final.refresh_from_db()
        self.assertEqual(final.points, 99)
        self.assertEqual(self.lifetime(BapLifetimeTotal).points, 10)


class RepairCommandTests(BapTotalsTestCase):

    def test_rebuilds_missed_totals_and_removes_stale_ones(self):
        for bap_year, points in ((self.y2025, 20), (self.y2026, 10)):
            BapSubmission.objects.create(name='x', aquarist=self.member, club=self.club, speciesInstance=self.si_cares,
                                         species=self.cares, bap_year=bap_year, year=bap_year.year_label,
                                         points=points, status=APRV)
        BapLifetimeTotal.objects.create(aquarist=self.admin, club=self.club, points=50)

        call_command('recalculate_bap_totals', stdout=io.StringIO())

        self.assertEqual(self.lifetime(BapLifetimeTotal).points, 20)
        self.assertEqual(self.lifetime(SmpLifetimeTotal).points, 30)
        self.assertEqual(SmpLeaderboard.objects.get(aquarist=self.member, bap_year=self.y2026).points, 10)
        self.assertFalse(BapLifetimeTotal.objects.filter(aquarist=self.admin).exists())
