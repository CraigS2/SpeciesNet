"""
CARES clarification response: the login-free page an aquarist reaches from the
"needs clarification" (Pending) status email. They can edit Species Source and/or
replace the verification photo; saving moves the registration from Pending back to
Open, where approvers watch for it, and notifies the species' approvers.
"""
import logging

from django.db import transaction
from django.utils import timezone

from pending_actions.models import PendingAction
from species.asn_tools.asn_img_tools import processUploadedImageFile
from species.models import CaresRegistration

logger = logging.getLogger(__name__)

Status = CaresRegistration.CaresRegistrationStatus
# Open is still answerable so the aquarist can correct a save until an approver decides
ANSWERABLE_STATUSES = (Status.PENDING, Status.OPEN)


def link_registration(action):
    """
    The registration this clarification link may still update, or None once the
    request is settled: the registration was decided (Approved, Declined, ...), or a
    newer status email for it was sent, which supersedes this link.
    """
    registration = CaresRegistration.objects.select_related('species').filter(pk=action.payload.get('registration_id')).first()
    if registration is None or registration.status not in ANSWERABLE_STATUSES:
        return None
    if 'clarification' in action.payload:
        if not action.payload['clarification']:
            return None
    # Emails sent before the flag existed: still unanswered and the registration still Pending
    elif action.status != PendingAction.Status.PENDING or registration.status != Status.PENDING:
        return None
    superseded = PendingAction.objects.filter(
        action_type_id=action.action_type_id,
        payload__registration_id=registration.id,
        pk__gt=action.pk,
    ).exists()
    return None if superseded else registration


def apply_clarification(action, registration, species_source, photo, request):
    """
    Save one clarification response. The old source text and photo path are kept
    in the action's response_data; the old photo file is not deleted.
    Returns the list of change lines for the confirmation page.
    """
    from species.services.email_services import send_new_registration_notification

    old_source = registration.species_source
    old_photo = registration.verification_photo.name if registration.verification_photo else ''
    lines = []
    with transaction.atomic():
        fields = ['lastUpdated']
        if species_source != old_source:
            registration.species_source = species_source
            fields.append('species_source')
            lines.append('Species Source updated')
        if registration.status == Status.PENDING:
            registration.status = Status.OPEN
            fields.append('status')
        if photo:
            # Assigning a new file leaves the old one on disk
            registration.verification_photo = photo
            fields.append('verification_photo')
            lines.append('New photo uploaded')
        registration.save(update_fields=fields)

        response_data = action.response_data or {}
        response_data.setdefault('saves', []).append({
            'saved_at': timezone.now().isoformat(),
            'old_species_source': old_source if 'species_source' in fields else None,
            'old_photo': old_photo if photo else None,
        })
        action.response_data = response_data
        update_fields = ['response_data']
        if action.status == PendingAction.Status.PENDING:
            action.status = PendingAction.Status.COMPLETED
            action.responded_at = timezone.now()
            update_fields += ['status', 'responded_at']
        action.save(update_fields=update_fields)
        transaction.on_commit(lambda: send_new_registration_notification(registration, updated=True))

    # processUploadedImageFile opens image_field.path, so it runs after the save has written the upload
    if photo:
        name = registration.species.name if registration.species else registration.name
        processUploadedImageFile(registration.verification_photo, name, request)

    logger.info('CARES clarification saved via action %s for registration %s: %s',
                action.id, registration.id, ', '.join(lines) or 'no change')
    return lines
