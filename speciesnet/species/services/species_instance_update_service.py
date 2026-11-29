"""
Aquarist Species (SpeciesInstance) periodic update - Site 1.

See "Aquarist Species Periodic Update — Requirements.md". This module holds:
  - the "due for review" rule (whole aquarist: every kept species is included)
  - the staff / scheduled email campaign
  - the save routine used by the login-free review page
  - the nightly expiry of species whose owner didn't answer two requests

No species model changes: the review date is SpeciesInstance.lastUpdated,
request history lives in PendingAction payloads, and the audit of each save
lives in PendingAction.response_data.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from pending_actions.models import ActionType, PendingAction
from pending_actions.services import create_pending_action
from species.models import SpeciesInstance
from species.services.cares_update_service import _cancel_superseded, _queue_action

logger = logging.getLogger(__name__)

UPDATE_SLUG = 'species_instance_update'
EXPIRED_NOTICE_SLUG = 'species_instance_expired_notice'

EXPIRE_AFTER_REQUESTS = 2   # unanswered requests needed before a species can expire
REQUEST_GRACE_DAYS = 30     # the newest of those requests must be at least this old
# Campaign emails are staggered by cares_update_service.EMAIL_STAGGER_SECONDS (shared _queue_action).

SKIP_REASONS = {
    'not_selected': 'not selected',
    'proxy': 'proxy account',
    'inactive': 'inactive account',
    'blank_email': 'no email address',
    'email_blocked': 'email blocked',
    'asked_this_cycle': 'already asked this cycle',
}


def review_days():
    return settings.SPECIES_INSTANCE_REVIEW_DAYS


def _site_url():
    return (settings.SITE1_URL or settings.PENDING_ACTION_BASE_URL or '').rstrip('/')


def _new_campaign_id():
    return f"species-{timezone.now().strftime('%Y%m%d%H%M%S')}"


def _get_action_type(slug):
    return ActionType.objects.get(slug=slug, is_active=True)


def _normalize_emails(emails):
    if not emails:
        return None
    keys = {email.strip().lower() for email in emails if email and email.strip()}
    return keys or None


def aquarist_name(user):
    return user.get_full_name() or user.get_display_name()


def alphabetical(queryset):
    """Review order: alphabetical, so rows don't move when a save changes lastUpdated."""
    return queryset.order_by(Lower('species__name'), Lower('name'), 'id')


def _is_due(instance, cutoff):
    return instance.lastUpdated <= cutoff


def _users_asked_since(since):
    """User ids sent a species update request since the given time (any status)."""
    actions = PendingAction.objects.filter(action_type__slug=UPDATE_SLUG, created_at__gt=since)
    return {action.payload.get('user_id') for action in actions.only('payload')}


def _skip_reason(user, asked):
    if user.is_proxy:
        return 'proxy'
    if not user.is_active:
        return 'inactive'
    if not (user.email or '').strip():
        return 'blank_email'
    if user.is_email_blocked:
        return 'email_blocked'
    if user.id in asked:
        return 'asked_this_cycle'
    return ''


# ---------------------------------------------------------------------------
# Campaign
# ---------------------------------------------------------------------------

def plan_campaign(now=None, emails=None):
    """
    Preview of a campaign. Writes nothing; send_campaign() sends exactly this plan.
    An aquarist is due when any kept species is at least review_days() old; the
    email then covers all of their kept species. emails limits the campaign to
    those aquarists (they must still be due).
    """
    now = now or timezone.now()
    interval_days = review_days()
    cutoff = now - timedelta(days=interval_days)
    limit = _normalize_emails(emails)

    by_user = {}
    for instance in alphabetical(SpeciesInstance.objects.filter(currently_keep=True).select_related('user', 'species')):
        by_user.setdefault(instance.user_id, []).append(instance)
    due = {user_id: instances for user_id, instances in by_user.items() if any(_is_due(si, cutoff) for si in instances)}

    asked = _users_asked_since(cutoff)
    recipients = []
    skipped = {reason: 0 for reason in SKIP_REASONS}
    for instances in due.values():
        user = instances[0].user
        if limit is not None and (user.email or '').strip().lower() not in limit:
            reason = 'not_selected'
        else:
            reason = _skip_reason(user, asked)
        if reason:
            skipped[reason] += 1
            continue
        recipients.append({
            'user': user,
            'to_email': user.email.strip(),
            'aquarist_name': aquarist_name(user),
            'instances': instances,
            'due_count': sum(1 for si in instances if _is_due(si, cutoff)),
        })

    recipients.sort(key=lambda r: (r['aquarist_name'].lower(), r['user'].id))
    matched = {r['to_email'].lower() for r in recipients}
    return {
        'interval_days': interval_days,
        'cutoff': cutoff,
        'limited_to': sorted(limit) if limit is not None else [],
        # selected emails that get nothing: unknown, nothing due, or skipped
        'unmatched_emails': sorted(limit - matched) if limit is not None else [],
        'recipients': recipients,
        'recipient_count': len(recipients),
        'instance_count': sum(len(r['instances']) for r in recipients),
        'due_count': sum(r['due_count'] for r in recipients),
        'skipped': skipped,
        'skipped_count': sum(skipped.values()),
    }


def send_campaign(message='', created_by=None, label='manual', emails=None):
    plan = plan_campaign(emails=emails)
    action_type = _get_action_type(UPDATE_SLUG)
    campaign_id = _new_campaign_id()
    for index, recipient in enumerate(plan['recipients']):
        _cancel_superseded(action_type, user_id=recipient['user'].id)
        _queue_action(action_type, {
            'campaign_id': campaign_id,
            'label': label,
            'limited': bool(plan['limited_to']),
            'interval_days': plan['interval_days'],
            'cutoff': plan['cutoff'].isoformat(),
            'message': message,
            'user_id': recipient['user'].id,
            'to_email': recipient['to_email'],
            'aquarist_name': recipient['aquarist_name'],
            'species_instance_ids': [si.id for si in recipient['instances']],
            'site_url': _site_url(),
            'token': '',
        }, index)

    who = created_by.username if created_by else 'scheduler'
    logger.info('%s queued %d species update emails (campaign %s, %d aquarist species)',
                who, plan['recipient_count'], campaign_id, plan['instance_count'])
    return {**plan, 'campaign_id': campaign_id}


# ---------------------------------------------------------------------------
# Review page: which rows a token may edit, and the save routine
# ---------------------------------------------------------------------------

def allowed_instances(action):
    """
    Server-side scope of a review link (requirements S-1): the payload snapshot,
    still owned by the payload user and still kept. Never built from the request.
    """
    payload = action.payload
    qs = SpeciesInstance.objects.filter(
        pk__in=payload.get('species_instance_ids', []),
        user_id=payload.get('user_id'),
        currently_keep=True,
    ).select_related('species')
    return list(alphabetical(qs))


def _yes_no(value):
    return 'Yes' if value else 'No'


FLAG_FIELDS = (
    # (POST prefix, field, label, turn-on only)
    ('sp', 'have_spawned', 'Spawned', True),
    ('rf', 'have_reared_fry', 'Reared fry', True),
    ('ya', 'young_available', 'Young available', False),
)


@transaction.atomic
def apply_species_instance_updates(action, allowed, post_data):
    """
    Save one review-page POST. Loops over the server-side allowed list (unticked
    checkboxes are absent from the POST), never over submitted keys. Every row
    is saved, so each one's lastUpdated restarts. Spawned and Reared fry can
    only be turned on here (P-7). Returns per-row results for the confirmation page.
    """
    results = []
    audit = {'saved_at': timezone.now().isoformat(), 'changes': [], 'confirmed': [], 'no_longer_kept': []}

    for instance in allowed:
        if f'keep_{instance.id}' not in post_data:
            instance.currently_keep = False
            instance.young_available = False
            instance.save(update_fields=['currently_keep', 'young_available', 'lastUpdated'])
            audit['no_longer_kept'].append(instance.id)
            results.append({'instance': instance, 'changed': True, 'lines': ['No longer kept']})
            continue

        change = {'species_instance_id': instance.id}
        lines = []
        for prefix, field, label, turn_on_only in FLAG_FIELDS:
            old = getattr(instance, field)
            new = f'{prefix}_{instance.id}' in post_data
            if turn_on_only:
                new = old or new
            if new != old:
                change[field] = [old, new]
                lines.append(f'{label}: {_yes_no(old)} to {_yes_no(new)}')
                setattr(instance, field, new)
        instance.save(update_fields=[field for _, field, _, _ in FLAG_FIELDS] + ['lastUpdated'])

        if lines:
            audit['changes'].append(change)
        else:
            audit['confirmed'].append(instance.id)
        results.append({'instance': instance, 'changed': bool(lines), 'lines': lines or ['Confirmed, no change']})

    response_data = action.response_data or {}
    response_data.setdefault('saves', []).append(audit)
    action.response_data = response_data
    update_fields = ['response_data']
    if action.status == PendingAction.Status.PENDING:
        action.status = PendingAction.Status.COMPLETED
        action.responded_at = timezone.now()
        update_fields += ['status', 'responded_at']
    action.save(update_fields=update_fields)

    logger.info('Species update saved via action %s (user %s): changed=%d confirmed=%d no_longer_kept=%d',
                action.id, action.payload.get('user_id'), len(audit['changes']), len(audit['confirmed']),
                len(audit['no_longer_kept']))
    return results


# ---------------------------------------------------------------------------
# Nightly expiry
# ---------------------------------------------------------------------------

def requests_by_instance(instance_ids=None):
    """Instance id -> [(user_id, created_at)] for every update request whose snapshot included it."""
    wanted = set(instance_ids) if instance_ids is not None else None
    by_instance = {}
    for action in PendingAction.objects.filter(action_type__slug=UPDATE_SLUG).only('payload', 'created_at'):
        for instance_id in action.payload.get('species_instance_ids', []):
            if wanted is None or instance_id in wanted:
                by_instance.setdefault(instance_id, []).append((action.payload.get('user_id'), action.created_at))
    return by_instance


def _should_expire(instance, requests, asked_by):
    """Two or more requests to the current owner since the last save, the newest at least REQUEST_GRACE_DAYS old."""
    since_update = [created for user_id, created in requests if user_id == instance.user_id and created > instance.lastUpdated]
    return len(since_update) >= EXPIRE_AFTER_REQUESTS and max(since_update) <= asked_by


def expire_unconfirmed(now=None, dry_run=False):
    """
    Marks kept species no longer kept when their owner didn't answer two update
    requests, and sends each owner one notice listing them. Any save of a
    species after a request moves lastUpdated past it, so the count restarts.
    A species never asked (proxy, blocked email, schedule off) never expires.
    """
    now = now or timezone.now()
    asked_by = now - timedelta(days=REQUEST_GRACE_DAYS)
    requests = requests_by_instance()
    candidates = SpeciesInstance.objects.filter(currently_keep=True, pk__in=list(requests)).select_related('user', 'species')
    to_expire = [si for si in alphabetical(candidates) if _should_expire(si, requests[si.id], asked_by)]

    by_user = {}
    for instance in to_expire:
        by_user.setdefault(instance.user_id, []).append(instance)

    notices = 0
    if not dry_run:
        with transaction.atomic():
            for instance in to_expire:
                instance.currently_keep = False
                instance.young_available = False
                instance.save(update_fields=['currently_keep', 'young_available', 'lastUpdated'])
        notices = _send_expired_notices(by_user, now)

    logger.info('%sSpecies update expiry: expired=%d aquarists=%d notices=%d',
                '[DRY-RUN] ' if dry_run else '', len(to_expire), len(by_user), notices)
    return {
        'expired': [si.id for si in to_expire],
        'by_user': by_user,
        'notices': notices,
        'dry_run': dry_run,
    }


def _send_expired_notices(by_user, now):
    """One information-only notice per aquarist (requirements E-5). Skipped when they can't be emailed."""
    action_type = _get_action_type(EXPIRED_NOTICE_SLUG)
    sent = 0
    for instances in by_user.values():
        user = instances[0].user
        if not (user.email or '').strip() or user.is_email_blocked:
            continue
        create_pending_action(action_type, user=None, payload={
            'user_id': user.id,
            'to_email': user.email.strip(),
            'aquarist_name': aquarist_name(user),
            'species_instance_ids': [si.id for si in instances],
            'expired_on': timezone.localdate(now).isoformat(),
            'site_url': _site_url(),
        }, enqueue_email=True)
        sent += 1
    return sent


# ---------------------------------------------------------------------------
# Staff update overview page
# ---------------------------------------------------------------------------

BAND_READY = 'ready'
BAND_ASKED = 'asked'
BAND_EXPIRING = 'expiring'
BAND_CANNOT_EMAIL = 'cannot_email'
BAND_LABELS = {
    BAND_READY: 'Ready to ask',
    BAND_ASKED: 'Asked this cycle',
    BAND_EXPIRING: 'Expiring',
    BAND_CANNOT_EMAIL: "Can't email",
}
REQUEST_STATUS_LABELS = {
    PendingAction.Status.PENDING: 'No response yet',
    PendingAction.Status.COMPLETED: 'Responded',
    PendingAction.Status.CANCELLED: 'Replaced by a newer request',
    PendingAction.Status.EXPIRED: 'Link expired, no response',
}


def _latest_request_by_user(user_ids):
    wanted = set(user_ids)
    latest = {}
    actions = PendingAction.objects.filter(action_type__slug=UPDATE_SLUG).order_by('-created_at')
    for action in actions.only('payload', 'status', 'created_at'):
        user_id = action.payload.get('user_id')
        if user_id in wanted and user_id not in latest:
            latest[user_id] = action
    return latest


def update_overview(now=None):
    """
    One row per aquarist with a kept species past the review window: whether
    they can be asked now (the same due rule as the campaign), their last
    request, and when their species expire. Dates mirror expire_unconfirmed():
    a species expires REQUEST_GRACE_DAYS after its second unanswered request.
    """
    now = now or timezone.now()
    cutoff = now - timedelta(days=review_days())

    by_user = {}
    for instance in SpeciesInstance.objects.filter(currently_keep=True).select_related('user'):
        by_user.setdefault(instance.user_id, []).append(instance)
    by_user = {user_id: instances for user_id, instances in by_user.items() if any(_is_due(si, cutoff) for si in instances)}

    asked = _users_asked_since(cutoff)
    requests = requests_by_instance([si.id for instances in by_user.values() for si in instances])
    latest = _latest_request_by_user(by_user)

    rows = []
    for user_id, instances in by_user.items():
        user = instances[0].user
        reason = _skip_reason(user, asked)
        unanswered = {}
        for si in instances:
            unanswered[si.id] = [created for owner_id, created in requests.get(si.id, [])
                                 if owner_id == user_id and created > si.lastUpdated]
        expiry_dates = [max(dates) + timedelta(days=REQUEST_GRACE_DAYS)
                        for dates in unanswered.values() if len(dates) >= EXPIRE_AFTER_REQUESTS]
        oldest = min(si.lastUpdated for si in instances)
        last_request = latest.get(user_id)

        if expiry_dates:
            band = BAND_EXPIRING
        elif reason == 'asked_this_cycle':
            band = BAND_ASKED
        elif reason:
            band = BAND_CANNOT_EMAIL
        else:
            band = BAND_READY
        rows.append({
            'user': user,
            'aquarist_name': aquarist_name(user),
            'email_key': (user.email or '').strip().lower(),
            'can_ask': not reason,
            'skip_reason': SKIP_REASONS.get(reason, ''),
            'band': band,
            'band_label': BAND_LABELS[band],
            'kept_count': len(instances),
            'due_count': sum(1 for si in instances if _is_due(si, cutoff)),
            'oldest_update': oldest,
            'days_since_update': (now - oldest).days,
            'unanswered_requests': max(len(dates) for dates in unanswered.values()),
            'expires_on': timezone.localdate(min(expiry_dates)) if expiry_dates else None,
            'expiring_count': len(expiry_dates),
            'last_request': last_request,
            'last_request_status': REQUEST_STATUS_LABELS.get(last_request.status, last_request.status) if last_request else '',
        })
    return rows


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

def update_page_url(action, token):
    site_url = action.payload.get('site_url', '').rstrip('/')
    return f"{site_url}{reverse('species_instance_update', args=[token])}"


def aquarist_page_url(action):
    site_url = action.payload.get('site_url', '').rstrip('/')
    return f"{site_url}{reverse('aquarist', args=[action.payload['user_id']])}"


def image_url(action, instance):
    """Absolute thumbnail URL for emails, or '' when the species has no photo."""
    if not instance.aquarist_species_image:
        return ''
    return f"{action.payload.get('site_url', '').rstrip('/')}{instance.aquarist_species_image.url}"
