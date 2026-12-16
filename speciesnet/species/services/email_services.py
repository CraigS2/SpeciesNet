import logging

from django.conf import settings

from pending_actions.models import ActionType
from pending_actions.services import create_pending_action
from species.asn_tools.asn_cares_tools import get_notification_approvers

logger = logging.getLogger(__name__)


def _get_action_type(slug):
    return ActionType.objects.get(slug=slug, is_active=True)



def send_new_registration_notification(registration, updated=False):
    """
    Queue Site 2 new registration notifications to all matching CARES approvers.
    This is an FYI notification, so it uses the pending-actions email pipeline
    without requiring a response workflow. updated=True sends the "Updated CARES
    Registration" variant, after an aquarist answers a clarification request.
    """

    print ('Email services start: send_new_registration_notification')

    if registration is None or registration.species is None:
        logger.error('send_new_registration_notification called with invalid registration.')
        return 0

    approvers = get_notification_approvers(registration.species)
    action_type = _get_action_type('cares_new_registration_notification')
    queued = 0

    for cares_approver in approvers:
        approver_user = cares_approver.approver
        if approver_user is None or not approver_user.email:
            logger.error(
                'CARES approver notification skipped due to missing email. approver_id=%s approver_name=%s',
                cares_approver.id,
                cares_approver.name,
            )
            continue

        print ('Email services create_pending_action email to: ' + approver_user.username)
        create_pending_action(
            action_type,
            user=approver_user,
            payload={
                'registration_id': registration.id,
                'to_email': approver_user.email,
                'approver_name': approver_user.get_full_name() or cares_approver.name,
                'username': approver_user.username,
                'site2_url': settings.SITE2_URL,
                'updated': updated,
            },
            enqueue_email=True,
        )
        queued += 1

    logger.info('Queued %s CARES registration notifications for registration_id=%s', queued, registration.id)
    return queued



def send_status_change_email(registration, subject, body):
    """
    Queue status-change notification to registrant using the shared pending-actions
    framework, sent asynchronously. A Pending ("needs clarification") email carries a
    link to the clarification page, valid for CARES_PENDING_RESPONSE_LINK_DAYS; other
    statuses are informational. Replies go to DEFAULT_FROM_EMAIL, as for every site email.
    """
    if registration is None or not registration.aquarist_email:
        logger.error('Status change email not sent: missing registration or aquarist_email.')
        return False

    clarification = registration.status == registration.CaresRegistrationStatus.PENDING
    action_type = _get_action_type('cares_status_change')
    action, token = create_pending_action(
        action_type,
        user=None,
        ttl_hours=settings.CARES_PENDING_RESPONSE_LINK_DAYS * 24 if clarification else None,
        payload={
            'registration_id': registration.id,
            'to_email': registration.aquarist_email,
            'aquarist_name': registration.aquarist_name,
            'subject': subject,
            'body': body,
            'reply_to': settings.DEFAULT_FROM_EMAIL,
            'site_url': settings.SITE2_URL or settings.SITE1_URL,
            'clarification': clarification,
            'token': '',
        },
        enqueue_email=False,
    )
    action.payload['token'] = token
    action.save(update_fields=['payload'])
    from pending_actions.tasks import send_action_email
    send_action_email.apply_async(args=[action.id], queue='emails')
    logger.info('Queued CARES status-change notification registration_id=%s pending_action_id=%s', registration.id, action.id)
    return True


def send_registration_summary_email(email, registrations):
    """
    Queue a CARES registration summary email to *email*, listing *registrations*.
    Used by the anonymous "check your CARES registration status" lookup so the
    summary goes to the email's actual owner, rather than being rendered on the
    page to whoever happened to type that address in.
    """
    action_type = _get_action_type('cares_registration_summary')
    create_pending_action(
        action_type,
        user=None,
        payload={
            'to_email': email,
            'registration_ids': [r.id for r in registrations],
        },
        enqueue_email=True,
    )
    logger.info('Queued CARES registration summary email to=%s registration_count=%s', email, len(registrations))


def send_notes_required_email(*, submission, program):
    species_instance = submission.speciesInstance
    if species_instance is None or submission.aquarist is None or not submission.aquarist.email:
        logger.error('Notes required email skipped: missing species instance or aquarist email.')
        return False

    from species.services.notes_service import notes_requirements_met

    check = notes_requirements_met(species_instance, submission.club)
    missing_fields = check.get('missing_fields', [])
    if not missing_fields:
        return False

    action_type = _get_action_type('bap_notes_required')
    subject = f'ASN: Additional {program} notes required for {species_instance.species.name}'
    action, token = create_pending_action(
        action_type,
        user=submission.aquarist,
        payload={
            'to_email': submission.aquarist.email,
            'subject': subject,
            'speciesInstance_id': species_instance.id,
            'missing_fields': missing_fields,
            'program': program,
            'bap_submission_id': submission.id if program == 'BAP' else None,
            'smp_submission_id': submission.id if program == 'SMP' else None,
            'site_url': settings.SITE1_URL or settings.SITE2_URL,
            'token': '',
        },
        enqueue_email=False,
    )
    action.payload['token'] = token
    action.save(update_fields=['payload'])
    from pending_actions.tasks import send_action_email
    send_action_email.apply_async(args=[action.id], queue='emails')
    logger.info('Queued %s notes-required pending action submission_id=%s', program, submission.id)
    return True
