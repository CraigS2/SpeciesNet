"""
BAP and SMP leaderboard totals ("BAP Leaderboard and SMP — Requirements.md").

BAP and SMP share one submission workflow (BapSubmission). What an approved submission
counts toward is worked out here, not stored:
  BAP - the aquarist's first approved submission for a species (the award)
  SMP - every approved submission of a CARES species: the award year and each later year

Totals are kept up to date per aquarist when their submissions change (approve, edit, delete)
and per club when its tiers change, so the leaderboard pages only read. Only OPEN BAP years
get current-year rows; closed years keep their final rows. Lifetime totals cover every year.
"""
import logging

from django.db import transaction

logger = logging.getLogger(__name__)

APPROVED = 'APRV'


def _models():
    from species.models import (BapLeaderboard, BapLifetimeTotal, BapSubmission, BapTier, BapYear,
                                SmpLeaderboard, SmpLifetimeTotal)
    return BapLeaderboard, BapLifetimeTotal, BapSubmission, BapTier, BapYear, SmpLeaderboard, SmpLifetimeTotal


def submission_species(submission):
    if submission.species_id:
        return submission.species
    return submission.speciesInstance.species if submission.speciesInstance else None


def is_cares_submission(submission):
    species = submission_species(submission)
    return bool(species and species.render_cares)


def _species_key(submission):
    species = submission_species(submission)
    return species.id if species else ('submission', submission.id)


def classify(submissions):
    """Split one aquarist's approved submissions in one club into (BAP awards, SMP years)."""
    awards, smp_years = [], []
    seen = set()
    for submission in sorted(submissions, key=lambda s: (s.year, s.created, s.id)):
        key = _species_key(submission)
        if key not in seen:
            seen.add(key)
            awards.append(submission)
        if is_cares_submission(submission):
            smp_years.append(submission)
    return awards, smp_years


def _resolve_tier(tiers, points):
    """Highest tier reached, as tier_service.resolve_tier_for_points, from an in-memory list."""
    reached = [tier for tier in tiers if tier.threshold_points <= points]
    return max(reached, key=lambda tier: (tier.threshold_points, tier.sort_order)) if reached else None


def _year_values(submissions, count_cares):
    by_year = {}
    for submission in submissions:
        if submission.bap_year_id is None:
            continue
        values = by_year.setdefault(submission.bap_year_id, {'species_count': 0, 'points': 0})
        if count_cares:
            values.setdefault('cares_species_count', 0)
        values['species_count'] += 1
        values['points'] += submission.points
        if count_cares and is_cares_submission(submission):
            values['cares_species_count'] += 1
    return by_year


def _write_year_rows(model, aquarist_id, club_id, submissions, count_cares, open_year_ids):
    wanted = {year_id: values for year_id, values in _year_values(submissions, count_cares).items()
              if year_id in open_year_ids}
    by_year = {sub.bap_year_id: sub for sub in submissions}
    existing = model.objects.filter(aquarist_id=aquarist_id, club_id=club_id, bap_year_id__in=open_year_ids,
                                    is_final=False).order_by('id')
    kept = set()
    for row in existing:
        values = wanted.get(row.bap_year_id)
        if values is None or row.bap_year_id in kept:     # no longer earned, or a stray duplicate row
            row.delete()
            continue
        kept.add(row.bap_year_id)
        if any(getattr(row, field) != value for field, value in values.items()):
            for field, value in values.items():
                setattr(row, field, value)
            row.save()
    for year_id, values in wanted.items():
        if year_id not in kept:
            sub = by_year[year_id]
            model.objects.create(name=f'{sub.bap_year.year_label} - {sub.club.name} - {sub.aquarist.username}',
                                 aquarist_id=aquarist_id, club_id=club_id, bap_year_id=year_id,
                                 year=sub.bap_year.year_label, **values)


def _write_lifetime(model, aquarist_id, club_id, submissions, tiers, count_cares):
    if not submissions:
        model.objects.filter(aquarist_id=aquarist_id, club_id=club_id).delete()
        return
    dated = [sub for sub in submissions if sub.bap_year_id]
    points = sum(sub.points for sub in submissions)
    values = {
        'species_count': len({_species_key(sub) for sub in submissions}),
        'points': points,
        'current_tier': _resolve_tier(tiers, points),
        'first_award_year': min(dated, key=lambda s: s.bap_year.year_label).bap_year if dated else None,
        'last_award_year': max(dated, key=lambda s: s.bap_year.year_label).bap_year if dated else None,
    }
    if count_cares:
        values['cares_species_count'] = sum(1 for sub in submissions if is_cares_submission(sub))
    row = model.objects.filter(aquarist_id=aquarist_id, club_id=club_id).first()
    if row is None:
        model.objects.create(aquarist_id=aquarist_id, club_id=club_id, **values)
    elif any(getattr(row, field) != value for field, value in values.items()):
        for field, value in values.items():
            setattr(row, field, value)
        row.save()


def refresh_aquarist_totals(aquarist_id, club_id):
    """Recalculate one aquarist's current-year and Lifetime rows (BAP and SMP) in one club.
    Writes only the rows whose values changed."""
    if not aquarist_id or not club_id:
        return
    BapLeaderboard, BapLifetimeTotal, BapSubmission, BapTier, BapYear, SmpLeaderboard, SmpLifetimeTotal = _models()
    submissions = list(BapSubmission.objects.filter(aquarist_id=aquarist_id, club_id=club_id, status=APPROVED)
                       .select_related('species', 'speciesInstance__species', 'bap_year', 'club', 'aquarist'))
    awards, smp_years = classify(submissions)
    open_year_ids = set(BapYear.objects.filter(club_id=club_id, status=BapYear.Status.OPEN).values_list('id', flat=True))
    tiers = list(BapTier.objects.filter(club_id=club_id))
    with transaction.atomic():
        _write_year_rows(BapLeaderboard, aquarist_id, club_id, awards, True, open_year_ids)
        _write_year_rows(SmpLeaderboard, aquarist_id, club_id, smp_years, False, open_year_ids)
        _write_lifetime(BapLifetimeTotal, aquarist_id, club_id, awards,
                        [t for t in tiers if t.program == BapTier.Program.BAP], True)
        _write_lifetime(SmpLifetimeTotal, aquarist_id, club_id, smp_years,
                        [t for t in tiers if t.program == BapTier.Program.SMP], False)


def refresh_club_tiers(club_id):
    """Re-resolve every Lifetime row's tier after the club's tiers change (points are unchanged)."""
    _, BapLifetimeTotal, _, BapTier, _, _, SmpLifetimeTotal = _models()
    tiers = list(BapTier.objects.filter(club_id=club_id))
    for model, program in ((BapLifetimeTotal, BapTier.Program.BAP), (SmpLifetimeTotal, BapTier.Program.SMP)):
        program_tiers = [t for t in tiers if t.program == program]
        for row in model.objects.filter(club_id=club_id):
            tier = _resolve_tier(program_tiers, row.points)
            if row.current_tier_id != (tier.id if tier else None):
                row.current_tier = tier
                row.save(update_fields=['current_tier', 'lastUpdated'])


def recalculate_club_totals(club_id):
    """Rebuild every aquarist's totals in a club (the one-time repair and safety net). Returns the count."""
    BapLeaderboard, BapLifetimeTotal, BapSubmission, _, _, SmpLeaderboard, SmpLifetimeTotal = _models()
    aquarist_ids = set(BapSubmission.objects.filter(club_id=club_id, status=APPROVED).values_list('aquarist_id', flat=True))
    for model in (BapLeaderboard, BapLifetimeTotal, SmpLeaderboard, SmpLifetimeTotal):
        aquarist_ids |= set(model.objects.filter(club_id=club_id).values_list('aquarist_id', flat=True))
    aquarist_ids.discard(None)
    for aquarist_id in aquarist_ids:
        refresh_aquarist_totals(aquarist_id, club_id)
    return len(aquarist_ids)


def bap_award_ids(club_id, bap_year_id):
    """Ids of the approved submissions in a BAP year that are BAP awards (first approval of the species)."""
    _, _, BapSubmission, _, _, _, _ = _models()
    aquarist_ids = set(BapSubmission.objects.filter(club_id=club_id, bap_year_id=bap_year_id, status=APPROVED)
                       .values_list('aquarist_id', flat=True))
    submissions = BapSubmission.objects.filter(club_id=club_id, aquarist_id__in=aquarist_ids, status=APPROVED) \
        .select_related('species', 'speciesInstance__species')
    per_aquarist = {}
    for submission in submissions:
        per_aquarist.setdefault(submission.aquarist_id, []).append(submission)
    award_ids = set()
    for aquarist_submissions in per_aquarist.values():
        awards, _ = classify(aquarist_submissions)
        award_ids |= {sub.id for sub in awards if sub.bap_year_id == bap_year_id}
    return award_ids
