"""
Species Edit Drafts (Site 2) - "Species Edit Drafts — Requirements.md".

Site 2 Species Admins don't save Species directly: an edit, or a new species,
is saved as a draft that staff / is_admin approve (publish) or reject.

No species migration: each draft is one ImportArchive (named DRAFT_ARCHIVE_NAME,
source CSV, no file) holding one SpeciesImportStaging row. The row's new_* /
final_* columns hold the proposed values; changed_fields holds
{field: {'old', 'new'}} for every field that differs from the live species,
plus '_'-prefixed draft data (_draft, _base, _base_last_updated, _saved_by,
_photo, _photo_credit, _committed_at).
"""
import logging
from datetime import date

from django.conf import settings
from django.core.files.storage import default_storage
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from species.asn_tools.asn_img_tools import processUploadedImageFile
from species.asn_tools.asn_utils import find_species_by_name
from species.models import ImportArchive, Species, SpeciesImportStaging, User

logger = logging.getLogger(__name__)

DRAFT_ARCHIVE_NAME = 'species_edit_draft'
SAVED_SLUG = 'species_draft_saved'
DECIDED_SLUG = 'species_draft_decided'

Action = SpeciesImportStaging.ImportAction
Review = SpeciesImportStaging.ReviewStatus

# CaresSpeciesForm fields a draft carries (species_image travels as _photo)
FIELD_LABELS = {
    'name':                  'Scientific Name',
    'alt_name':              'Alternate Name',
    'common_name':           'Common Name',
    'description':           'Description',
    'global_region':         'Global Region',
    'local_distribution':    'Local Distribution',
    'cares_family':          'CARES Family',
    'cares_classification':  'CARES Classification',
    'cares_assessment_date': 'CARES Assessment Date',
    'iucn_red_list':         'IUCN Red List Status',
    'iucn_assessment_date':  'IUCN Assessment Date',
    'photo_credit':          'Photo Credit',
}
DRAFT_FIELDS = list(FIELD_LABELS)
TEXT_FIELDS = ('description', 'local_distribution')       # also stored in final_*
DATE_FIELDS = ('cares_assessment_date', 'iucn_assessment_date')


class DraftError(Exception):
    """A draft can't be saved or approved; the message is shown to the user."""


# values: every draft value is kept as text ('' for empty, ISO for dates)

def _as_text(value):
    if value is None:
        return ''
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _from_text(field, text):
    if field in DATE_FIELDS:
        return date.fromisoformat(text) if text else None
    return text


def live_values(species):
    return {field: _as_text(getattr(species, field)) for field in DRAFT_FIELDS}


def form_values(cleaned_data):
    return {field: _as_text(cleaned_data.get(field)) for field in DRAFT_FIELDS}


def proposed_values(draft):
    values = {}
    for field in DRAFT_FIELDS:
        if field == 'photo_credit':
            values[field] = (draft.changed_fields or {}).get('_photo_credit', '')
        elif field in TEXT_FIELDS:
            values[field] = getattr(draft, f'final_{field}')
        else:
            values[field] = getattr(draft, f'new_{field}')
    return values


def field_changes(draft):
    """{field: {'old', 'new'}} for the draft's changed fields, in form order."""
    changed = draft.changed_fields or {}
    return {field: changed[field] for field in DRAFT_FIELDS if field in changed}


def display_value(field, text):
    """A stored code shown with its label, e.g. 'CVU' -> 'Vulnerable'."""
    model_field = Species._meta.get_field(field)
    if model_field.choices and text:
        return str(dict(model_field.choices).get(text, text))   # labels are lazy; payloads need plain text
    return text


# lookups

def draft_rows():
    return SpeciesImportStaging.objects.filter(import_archive__name=DRAFT_ARCHIVE_NAME)


def open_draft(species):
    """The species' open (PENDING) edit draft, or None."""
    return (draft_rows().filter(action=Action.UPDATE, existing_species=species, review_status=Review.PENDING)
            .select_related('import_archive__aquarist').order_by('pk').first())


def open_new_draft_named(name):
    return draft_rows().filter(action=Action.NEW, new_name__iexact=name, review_status=Review.PENDING).first()


def form_initial(draft, species):
    """
    Values to fill the species form with: for an edit, the live species with
    the draft's changed fields laid over it, so a field changed directly
    since the draft was saved shows its new value; for NEW, the draft itself.
    """
    if species is None:
        return proposed_values(draft)
    values = live_values(species)
    values.update({field: change['new'] for field, change in field_changes(draft).items()})
    return values


def saved_by(draft):
    """[{'user', 'saved_at'}] oldest first, with User objects for display and email."""
    entries = (draft.changed_fields or {}).get('_saved_by', [])
    users = User.objects.in_bulk([entry['user_id'] for entry in entries])
    return [{'user': users.get(entry['user_id']), 'username': entry.get('username', ''), 'saved_at': entry['saved_at']}
            for entry in entries]


def stale_fields(draft):
    """Labels of fields changed on the live species since the draft was last saved (R-3)."""
    species = draft.existing_species
    if draft.action != Action.UPDATE or species is None:
        return []
    base = (draft.changed_fields or {}).get('_base', {})
    live = live_values(species)
    return [FIELD_LABELS[field] for field in DRAFT_FIELDS if field in base and live[field] != base[field]]


def draft_photo_url(draft):
    path = (draft.changed_fields or {}).get('_photo')
    return default_storage.url(path) if path else ''


def review_url(draft):
    return f"{(settings.SITE2_URL or '').rstrip('/')}{reverse('speciesDraft', args=[draft.pk])}"


def species_url(species):
    return f"{(settings.SITE2_URL or '').rstrip('/')}{reverse('caresSpecies', args=[species.pk])}"


# saving

def _store_photo(upload, species_name, request):
    """Resize and store a draft photo now, without touching any Species; returns the storage path."""
    holder = Species()
    holder.species_image.save(upload.name, upload, save=False)
    processUploadedImageFile(holder.species_image, species_name, request, save_instance=False)
    return holder.species_image.name


def _delete_photo(path):
    if path and default_storage.exists(path):
        default_storage.delete(path)


def save_draft(user, species, values, photo, request):
    """
    Create the draft, or update the open one (anyone with edit permission
    shares it). species is None for a NEW species draft. Species is never
    changed. Raises DraftError when nothing differs from the live species.
    Returns (draft, created).
    """
    live = live_values(species) if species else {field: '' for field in DRAFT_FIELDS}
    changes = {field: {'old': live[field], 'new': values[field]} for field in DRAFT_FIELDS if values[field] != live[field]}

    with transaction.atomic():
        draft = open_draft(species) if species else None
        has_photo = photo or (draft and (draft.changed_fields or {}).get('_photo'))
        if species and not changes and not has_photo:
            raise DraftError('Nothing differs from the current species, so no draft was saved.')
        created = draft is None
        if created:
            archive = ImportArchive.objects.create(name=DRAFT_ARCHIVE_NAME, aquarist=user,
                                                   source=ImportArchive.ImportSource.CSV)
            draft = SpeciesImportStaging(import_archive=archive, import_row_number=1,
                                         action=Action.UPDATE if species else Action.NEW, existing_species=species)
            meta = {'_draft': True, '_saved_by': []}
        else:
            meta = {key: value for key, value in (draft.changed_fields or {}).items() if key.startswith('_')}

        for field in DRAFT_FIELDS:
            if field != 'photo_credit':
                setattr(draft, f'new_{field}', values[field])
        for field in TEXT_FIELDS:
            setattr(draft, f'final_{field}', values[field])
        draft.new_category = species.category if species else Species._meta.get_field('category').default

        if photo:
            _delete_photo(meta.get('_photo'))       # a re-saved draft photo replaces the old one
            meta['_photo'] = _store_photo(photo, values['name'], request)
        meta['_photo_credit'] = values['photo_credit']
        meta['_base'] = live
        meta['_base_last_updated'] = species.lastUpdated.isoformat() if species else None
        meta['_saved_by'].append({'user_id': user.id, 'username': user.username, 'saved_at': timezone.now().isoformat()})
        draft.changed_fields = {**changes, **meta}
        draft.save()
        transaction.on_commit(lambda: _notify_saved(draft, user, first_save=created))

    logger.info('User %s saved species draft %s (%s): %s', user.username, draft.pk,
                'new' if created else 'updated', ', '.join(changes) or 'photo only')
    return draft, created


# review

def approve_draft(draft, reviewer, values, photo, note, request):
    """
    Publish the draft: apply the (reviewer-adjusted) values to Species, or
    create it, in one transaction. Returns the species.
    """
    author = draft.import_archive.aquarist
    meta = dict(draft.changed_fields or {})

    with transaction.atomic():
        if draft.action == Action.NEW:
            if find_species_by_name(values['name']) is not None:
                raise DraftError(f'A species named "{values["name"]}" already exists, so this new species draft can\'t be approved.')
            species = Species(created_by=author)
        else:
            species = Species.objects.filter(pk=draft.existing_species_id).first()
            if species is None:
                raise DraftError('The species for this draft no longer exists.')

        for field in DRAFT_FIELDS:
            setattr(species, field, _from_text(field, values[field]))
        species.render_cares = species.cares_classification != Species.CaresStatus.NOT_CARES_SPECIES
        species.last_edited_by = author

        if photo:
            _delete_photo(meta.get('_photo'))
            meta['_photo'] = _store_photo(photo, values['name'], request)
        if meta.get('_photo'):
            species.species_image.name = meta['_photo']
        species.save()

        for field in DRAFT_FIELDS:
            if field != 'photo_credit':
                setattr(draft, f'new_{field}', values[field])
        for field in TEXT_FIELDS:
            setattr(draft, f'final_{field}', values[field])
        # record what was published, against the species as it was when the draft was last saved
        base = meta.get('_base', {})
        changes = {field: {'old': base.get(field, ''), 'new': values[field]}
                   for field in DRAFT_FIELDS if values[field] != base.get(field, '')}
        meta['_photo_credit'] = values['photo_credit']
        meta['_committed_at'] = timezone.now().isoformat()
        draft.existing_species = species
        draft.changed_fields = {**changes, **{key: value for key, value in meta.items() if key.startswith('_')}}
        _close(draft, reviewer, Review.APPROVED, note, ImportArchive.ImportStatus.FULL)
        transaction.on_commit(lambda: _notify_decided(draft, species))

    logger.info('User %s approved species draft %s: %s (%s)', reviewer.username, draft.pk, species.name, species.pk)
    return species


def reject_draft(draft, reviewer, note):
    with transaction.atomic():
        _delete_photo((draft.changed_fields or {}).get('_photo'))
        _close(draft, reviewer, Review.REJECTED, note, ImportArchive.ImportStatus.FAIL)
        transaction.on_commit(lambda: _notify_decided(draft, draft.existing_species))
    logger.info('User %s rejected species draft %s', reviewer.username, draft.pk)


def _close(draft, reviewer, status, note, archive_status):
    draft.review_status = status
    draft.reviewed_by = reviewer
    draft.reviewed_at = timezone.now()
    draft.review_notes = note
    draft.save()
    archive = draft.import_archive
    archive.import_status = archive_status
    archive.save(update_fields=['import_status'])


# notifications (pending_actions: queued, archived in UserEmail)

def _reviewer_recipients():
    api_email = (getattr(settings, 'API_SERVICE_EMAIL', '') or '').strip().lower()
    users = User.objects.filter(is_admin=True, is_active=True).exclude(email='')
    return [user for user in users if user.email.strip().lower() != api_email]


def _draft_title(draft):
    return draft.existing_species.name if draft.existing_species else draft.new_name


def _change_lines(draft):
    lines = []
    for field, change in field_changes(draft).items():
        if field in TEXT_FIELDS:
            lines.append(f'{FIELD_LABELS[field]} changed')
        else:
            lines.append(f"{FIELD_LABELS[field]}: {display_value(field, change['old']) or '(empty)'} to "
                         f"{display_value(field, change['new']) or '(empty)'}")
    if (draft.changed_fields or {}).get('_photo'):
        lines.append('New photo')
    return lines


def _queue(slug, user, payload):
    from pending_actions.models import ActionType
    from pending_actions.services import create_pending_action
    action_type = ActionType.objects.filter(slug=slug, is_active=True).first()
    if action_type is None:
        logger.error('Species draft email not sent: ActionType %s missing or inactive', slug)
        return
    create_pending_action(action_type, user=user, payload=payload, enqueue_email=True)


def _notify_saved(draft, saver, first_save):
    for recipient in _reviewer_recipients():
        _queue(SAVED_SLUG, recipient, {
            'draft_id': draft.pk,
            'to_email': recipient.email,
            'recipient_name': recipient.get_full_name() or recipient.username,
            'saver_name': saver.get_full_name() or saver.username,
            'first_save': first_save,
            'is_new': draft.action == Action.NEW,
            'species_name': _draft_title(draft),
            'family': display_value('cares_family', draft.new_cares_family),
            'changes': _change_lines(draft),
            'review_url': review_url(draft),
        })


def _notify_decided(draft, species):
    approved = draft.review_status == Review.APPROVED
    for entry in {entry['user'].pk: entry for entry in saved_by(draft) if entry['user'] and entry['user'].email}.values():
        recipient = entry['user']
        _queue(DECIDED_SLUG, recipient, {
            'draft_id': draft.pk,
            'to_email': recipient.email,
            'recipient_name': recipient.get_full_name() or recipient.username,
            'approved': approved,
            'is_new': draft.action == Action.NEW,
            'species_name': species.name if (approved and species) else _draft_title(draft),
            'note': draft.review_notes,
            'species_url': species_url(species) if species else '',
        })
