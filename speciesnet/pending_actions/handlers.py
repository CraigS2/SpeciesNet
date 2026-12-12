from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import strip_tags

from species.models import CaresRegistration, UserEmail, SpeciesInstance, User

from .forms import BapNotesRequiredForm, ConfirmPendingActionForm
from .registry import ActionHandler, register


def _build_opt_out_url(action, token):
    """Absolute 'No thanks, stop inviting me' link for a club invitation email."""
    if not token:
        return ''
    base_url = action.payload.get('base_url', '').rstrip('/')
    return f"{base_url}{reverse('club_invite_opt_out', args=[token])}"


def _escape_html_text_content(text):
    """
    Escape only the characters that are actually unsafe when inserted into
    HTML TEXT CONTENT (as opposed to an attribute value): & < >. Straight
    quotes are left as literal characters - they don't need escaping outside
    an attribute context, and escaping them here just produced a visible
    &#x27;/&quot; in some clients instead of the quote it was meant to show
    (noticeable now that PASS1_SCOPE.md's normalization makes straight
    quotes common in species names/approver notes).
    """
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


@register('cares_status_change')
class CaresStatusChangeHandler(ActionHandler):
    response_form_class = ConfirmPendingActionForm

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'registration_id', 'subject', 'body', 'to_email', 'aquarist_name'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required CARES status payload values: {sorted(missing)}')

    def _get_registration(self, action):
        return CaresRegistration.objects.filter(pk=action.payload.get('registration_id')).first()

    def requires_response(self, action):
        """
        cares_status_change is shared by every registration status transition
        (approved, declined, pending-clarification, etc.) but only the PENDING
        status genuinely requires the aquarist to respond/clarify. All other
        status-change notifications are informational and should be considered
        complete once the email is sent — leaving them PENDING forever is misleading.
        """
        registration = self._get_registration(action)
        if registration is None:
            # Registration missing/deleted — nothing meaningful to wait on.
            return False
        return registration.status == CaresRegistration.CaresRegistrationStatus.PENDING

    def build_email_context(self, action, token=None):
        registration = CaresRegistration.objects.select_related('species', 'affiliate_club').get(pk=action.payload['registration_id'])
        token = token or action.payload.get('token')
        # Only a clarification request (sent while Pending) has something to respond to;
        # approved/declined emails are informational and carry no link.
        confirm_url = ''
        if token and action.payload.get('clarification'):
            confirm_path = reverse('cares_clarification', args=[token])
            site_url = action.payload.get('site_url', '').rstrip('/')
            confirm_url = f'{site_url}{confirm_path}' if site_url else confirm_path
        body = action.payload['body']
        escaped_body = _escape_html_text_content(body).replace('\n', '<br>')
        species_name = registration.species.name if registration.species else registration.name
        # Same selective escaping as escaped_body above, and for the same
        # reason: the template's {{ species_name }} would otherwise go
        # through Django's default autoescape, which escapes quotes too.
        escaped_species_name = _escape_html_text_content(species_name)
        archive_body = f"To: {action.payload['aquarist_name']}\n Email: {action.payload['to_email']}\n\n{body}"

        # If the aquarist selected a club, cc that club's CARES liaison (when
        # one is configured) so the club stays in the loop on its members'
        # registration decisions.
        cc = []
        club = registration.affiliate_club
        if club and club.cares_liason_email:
            cc.append(club.cares_liason_email)

        return {
            'action': action,
            'registration': registration,
            'species_name': species_name,
            'escaped_species_name': escaped_species_name,
            'subject': action.payload['subject'],
            'body': body,
            'escaped_body': escaped_body,
            'to_email': action.payload['to_email'],
            'aquarist_name': action.payload['aquarist_name'],
            'reply_to': action.payload.get('reply_to'),
            'confirm_url': confirm_url,
            'link_days': settings.CARES_PENDING_RESPONSE_LINK_DAYS,
            'cc': cc,
            'archive_name': f"CARES status update to {action.payload['aquarist_name']}",
            'archive_text': archive_body,
        }


@register('cares_new_registration_notification')
class CaresNewRegistrationNotificationHandler(ActionHandler):
    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'registration_id', 'to_email', 'approver_name'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required CARES notification payload values: {sorted(missing)}')

    def build_email_context(self, action, token=None):
        registration = CaresRegistration.objects.select_related('species').get(pk=action.payload['registration_id'])
        photo_url = None
        if registration.verification_photo:
            site_url = action.payload.get('site2_url', '').rstrip('/')
            if site_url:
                photo_url = f'{site_url}{registration.verification_photo.url}'
        html_body = render_to_string(
            'species/cares/email_new_registration.html',
            {
                'registration': registration,
                'species': registration.species,
                'photo_url': photo_url,
                'updated': action.payload.get('updated', False),
            },
        )
        plain_body = strip_tags(html_body)
        # updated: the aquarist answered a clarification request (Pending -> Open)
        subject_prefix = 'Updated CARES Registration' if action.payload.get('updated') else 'New CARES Registration'
        return {
            'registration': registration,
            'species': registration.species,
            'photo_url': photo_url,
            'subject': f'{subject_prefix}: {registration.species.name}',
            'to_email': action.payload['to_email'],
            'approver_name': action.payload['approver_name'],
            'archive_name': f"CARES registration notification to {action.payload['username']}",
            'archive_text': f"To: {action.payload['approver_name']}\nEmail: {action.payload['to_email']}\n{plain_body}",
            'send_to_user': action.user,
        }


@register('cares_registration_summary')
class CaresRegistrationSummaryHandler(ActionHandler):
    """
    FYI-only summary of all CaresRegistrations matching an email address,
    sent to that address itself rather than rendered to whoever typed it in
    — the anonymous "check your CARES registration status" lookup must not
    reveal registration details to someone who doesn't own that email.
    """
    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'to_email', 'registration_ids'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required CARES registration summary payload values: {sorted(missing)}')

    def build_email_context(self, action, token=None):
        to_email = action.payload['to_email']
        registrations = list(
            CaresRegistration.objects.filter(pk__in=action.payload['registration_ids'])
            .select_related('species', 'affiliate_club')
            .order_by('-date_requested')
        )
        html_body = render_to_string(
            'species/cares/email_registration_summary.html',
            {
                'registrations': registrations,
                'email': to_email,
                'registration_count': len(registrations),
            },
        )
        plain_body = strip_tags(html_body)
        return {
            'registrations': registrations,
            'email': to_email,
            'registration_count': len(registrations),
            'subject': 'Your CARES Registrations Summary',
            'to_email': to_email,
            'archive_name': f'CARES registration summary to {to_email}',
            'archive_text': plain_body,
        }


@register('proxy_user_invite')
class ProxyUserInviteHandler(ActionHandler):
    """
    Handles the proxy_user_invite action type.

    The invite email contains a single-use activation link.  The recipient
    lands on ProxyActivationView (not PendingActionConfirmView) which handles
    password-setting and account activation directly.  This handler's only
    responsibility is building the email context; there is no response form
    and on_completed is never called through the confirm view for this type.
    """

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'to_email', 'club_id', 'club_name', 'user_id', 'base_url'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required proxy invite payload values: {sorted(missing)}')

    def requires_response(self, action):
        return False

    def build_email_context(self, action, token=None):
        token = token or action.payload.get('token')
        base_url = action.payload.get('base_url', '').rstrip('/')
        # Activation URL handled by pending_actions.views.ProxyActivationView
        activation_path = reverse('proxy_activate', args=[token]) if token else ''
        activation_url = f'{base_url}{activation_path}' if base_url else activation_path
        club_name = action.payload.get('club_name', '')
        invited_by = action.payload.get('invited_by_username', '')
        return {
            'action': action,
            'to_email': action.payload['to_email'],
            'club_name': club_name,
            'invited_by_username': invited_by,
            'activation_url': activation_url,
            'opt_out_url': _build_opt_out_url(action, token),
            'subject': f'You have been invited to join {club_name} on AquaristSpecies',
            'archive_name': f'Proxy invite to {action.payload["to_email"]} for {club_name}',
            'archive_text': (
                f"Invited: {action.payload['to_email']}\n"
                f"Club: {club_name}\n"
                f"Invited by: {invited_by}\n"
                f"Activation URL: {activation_url}"
            ),
        }


@register('bap_join_invite')
class BapJoinInviteHandler(ActionHandler):
    """
    Informational email sent to active (non-proxy) users who appear on a BAP
    auction CSV but are not yet members of the importing club.

    The email lists the species from their rows and invites them to join the
    club to submit BAP entries.  No response is required.
    """

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'to_email', 'club_id', 'club_name', 'species_list'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required bap_join_invite payload values: {sorted(missing)}')

    def requires_response(self, action):
        return False

    def build_email_context(self, action, token=None):
        token = token or action.payload.get('token')
        club_name = action.payload.get('club_name', '')
        species_list = action.payload.get('species_list', [])
        join_url = action.payload.get('join_url', '')
        return {
            'action': action,
            'to_email': action.payload['to_email'],
            'club_name': club_name,
            'species_list': species_list,
            'join_url': join_url,
            'opt_out_url': _build_opt_out_url(action, token),
            'subject': f'Join {club_name} to submit BAP entries',
            'archive_name': f'BAP join invite to {action.payload["to_email"]} for {club_name}',
            'archive_text': (
                f"To: {action.payload['to_email']}\n"
                f"Club: {club_name}\n"
                f"Species: {', '.join(species_list)}\n"
                f"Join URL: {join_url}"
            ),
        }


@register('bap_notes_required')
class BapNotesRequiredHandler(ActionHandler):
    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'to_email', 'speciesInstance_id', 'missing_fields', 'program', 'subject'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required bap_notes_required payload values: {sorted(missing)}')

    def get_response_form_class(self, action=None):
        return BapNotesRequiredForm

    def build_email_context(self, action, token=None):
        token = token or action.payload.get('token')
        confirm_path = reverse('pending_action_confirm', args=[token]) if token else ''
        site_url = action.payload.get('site_url', '').rstrip('/')
        confirm_url = f'{site_url}{confirm_path}' if site_url else confirm_path
        si = SpeciesInstance.objects.filter(pk=action.payload.get('speciesInstance_id')).select_related('species').first()
        species_name = si.species.name if si and si.species else 'species'
        missing_fields = action.payload.get('missing_fields', [])
        return {
            'action': action,
            'subject': action.payload.get('subject'),
            'to_email': action.payload.get('to_email'),
            'confirm_url': confirm_url,
            'program': action.payload.get('program'),
            'species_name': species_name,
            'missing_fields': missing_fields,
            'archive_name': f'{action.payload.get("program")} notes request to {action.payload.get("to_email")}',
            'archive_text': f'{action.payload.get("program")} notes requested for {species_name}. Missing: {", ".join(missing_fields)}. Link: {confirm_url}',
            'body': f'Please provide the required notes for {species_name} to continue your {action.payload.get("program")} submission.',
        }

    def on_completed(self, action, response_data, request=None):
        species_instance = SpeciesInstance.objects.filter(pk=action.payload.get('speciesInstance_id')).first()
        if species_instance is None:
            return None
        update_fields = []
        if 'spawning_notes' in response_data:
            species_instance.spawning_notes = response_data.get('spawning_notes', '')
            update_fields.append('spawning_notes')
        if 'fry_rearing_notes' in response_data:
            species_instance.fry_rearing_notes = response_data.get('fry_rearing_notes', '')
            update_fields.append('fry_rearing_notes')
        if update_fields:
            species_instance.save(update_fields=update_fields)
        return None


# ---------------------------------------------------------------------------
# CARES Registration periodic update (Site 2) - see species/services/cares_update_service.py
# ---------------------------------------------------------------------------

def _cares_update_common_context(action):
    from species.services.cares_update_service import update_page_url
    token = action.payload.get('token')
    return {
        'action': action,
        'to_email': action.payload['to_email'],
        'update_url': update_page_url(action, token) if token else '',
        'expires_at': action.expires_at,
        'message': action.payload.get('message', ''),
        'admin_email': settings.ADMIN_EMAIL,
    }


class _CaresUpdateHandler(ActionHandler):
    """The update pages are served by CaresRegistrationUpdateView, not the generic confirm view."""
    required_keys = set()

    def validate_payload(self, payload):
        super().validate_payload(payload)
        missing = self.required_keys.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required CARES update payload values: {sorted(missing)}')

    def get_response_form_class(self, action=None):
        return None

    def requires_response(self, action):
        return True


@register('cares_registration_update_individual')
class CaresRegistrationUpdateIndividualHandler(_CaresUpdateHandler):
    required_keys = {'campaign_id', 'recipient_key', 'to_email', 'aquarist_name', 'registration_ids'}

    def build_email_context(self, action, token=None):
        from species.services.cares_update_service import REVIEWABLE_STATUSES
        registrations = list(
            CaresRegistration.objects.filter(pk__in=action.payload['registration_ids'], status__in=REVIEWABLE_STATUSES)
            .select_related('species').order_by('species__name')
        )
        context = _cares_update_common_context(action)
        species_lines = [
            f"{reg.species.name if reg.species else reg.name}: Breeding Group {'Yes' if reg.species_has_spawned else 'No'}, "
            f"Young Available {'Yes' if reg.young_available else 'No'}"
            f"{' (Expired)' if reg.status == CaresRegistration.CaresRegistrationStatus.EXPIRED else ''}"
            for reg in registrations
        ]
        context.update({
            'subject': 'Please review your CARES registrations',
            'aquarist_name': action.payload['aquarist_name'],
            'registrations': registrations,
            'archive_name': f"CARES update request to {action.payload['to_email']} ({action.payload['campaign_id']})",
            # No token URL in the archive
            'archive_text': (
                f"To: {action.payload['aquarist_name']} <{action.payload['to_email']}>\n"
                f"Campaign: {action.payload['campaign_id']}\n\n" + '\n'.join(species_lines)
            ),
        })
        return context


@register('cares_registration_update_liaison')
class CaresRegistrationUpdateLiaisonHandler(_CaresUpdateHandler):
    required_keys = {'campaign_id', 'club_id', 'to_email', 'liaison_name', 'registration_ids'}

    def build_email_context(self, action, token=None):
        from species.services.cares_update_service import REVIEWABLE_STATUSES, club_for_action
        club = club_for_action(action)
        registrations = CaresRegistration.objects.filter(
            pk__in=action.payload['registration_ids'], status__in=REVIEWABLE_STATUSES,
        )
        members = {}
        for reg in registrations:
            key = (reg.aquarist_email or '').strip().lower()
            member = members.setdefault(key, {'aquarist_name': reg.aquarist_name, 'species_count': 0})
            member['species_count'] += 1
        member_list = sorted(members.values(), key=lambda m: m['aquarist_name'].lower())
        acronym = club.acronym if club else 'CARES'
        context = _cares_update_common_context(action)
        context.update({
            'subject': f'{acronym}: CARES registrations needing an update',
            'club': club,
            'liaison_name': action.payload.get('liaison_name', ''),
            'members': member_list,
            'archive_name': f"CARES liaison update request to {action.payload['to_email']} ({action.payload['campaign_id']})",
            'archive_text': (
                f"To: {action.payload.get('liaison_name', '')} <{action.payload['to_email']}>\n"
                f"Club: {club.name if club else action.payload['club_id']}\n"
                f"Campaign: {action.payload['campaign_id']}\n\n"
                + '\n'.join(f"{m['aquarist_name']}: {m['species_count']} species" for m in member_list)
            ),
        })
        return context


# Self-service requests from the Registration Lookup page ("CARES Registration Self-Service Update — Requirements.md")

def _self_request_context(action):
    """Live list of the request's registrations (Closed and old Declined drop out), and the link only if any can be updated."""
    from species.services.cares_update_service import is_editable, listed_registrations
    registrations = list(listed_registrations(CaresRegistration.objects.filter(pk__in=action.payload['registration_ids'])))
    registrations.sort(key=lambda reg: (reg.aquarist_name.lower(), reg.species.name if reg.species else reg.name))
    has_editable = any(is_editable(reg) for reg in registrations)
    minutes = settings.CARES_SELF_REQUEST_THROTTLE_MINUTES
    context = _cares_update_common_context(action)
    if not has_editable:
        context['update_url'] = ''
    context.update({
        'registrations': registrations,
        'has_editable': has_editable,
        'throttle_text': 'once an hour' if minutes == 60 else f'once every {minutes} minutes',
    })
    return context


def _self_request_lines(registrations, with_member=False):
    return '\n'.join(
        f"{reg.aquarist_name + ': ' if with_member else ''}{reg.species.name if reg.species else reg.name} - "
        f"{reg.get_status_display()}, Breeding Group {'Yes' if reg.species_has_spawned else 'No'}, "
        f"Young Available {'Yes' if reg.young_available else 'No'}"
        for reg in registrations
    )


@register('cares_registration_request_individual')
class CaresRegistrationRequestIndividualHandler(_CaresUpdateHandler):
    required_keys = {'recipient_key', 'to_email', 'aquarist_name', 'registration_ids'}

    def build_email_context(self, action, token=None):
        context = _self_request_context(action)
        context['registrations'].sort(key=lambda reg: reg.species.name if reg.species else reg.name)
        context.update({
            'subject': 'Your CARES registrations',
            'aquarist_name': action.payload['aquarist_name'],
            'archive_name': f"CARES self-service request to {action.payload['to_email']}",
            # No token URL in the archive
            'archive_text': (
                f"To: {action.payload['aquarist_name']} <{action.payload['to_email']}>\n\n"
                + _self_request_lines(context['registrations'])
            ),
        })
        return context


@register('cares_registration_request_liaison')
class CaresRegistrationRequestLiaisonHandler(_CaresUpdateHandler):
    required_keys = {'recipient_key', 'club_id', 'to_email', 'liaison_name', 'registration_ids'}

    def build_email_context(self, action, token=None):
        from species.services.cares_update_service import club_for_action
        club = club_for_action(action)
        context = _self_request_context(action)
        members = {}
        for reg in context['registrations']:
            key = (reg.aquarist_email or '').strip().lower()
            members.setdefault(key, {'aquarist_name': reg.aquarist_name, 'registrations': []})['registrations'].append(reg)
        acronym = club.acronym if club else 'CARES'
        context.update({
            'subject': f'{acronym}: club CARES registrations',
            'club': club,
            'liaison_name': action.payload.get('liaison_name', ''),
            'members': sorted(members.values(), key=lambda m: m['aquarist_name'].lower()),
            'archive_name': f"CARES liaison self-service request to {action.payload['to_email']}",
            'archive_text': (
                f"To: {action.payload.get('liaison_name', '')} <{action.payload['to_email']}>\n"
                f"Club: {club.name if club else action.payload['club_id']}\n\n"
                + _self_request_lines(context['registrations'], with_member=True)
            ),
        })
        return context


@register('cares_registration_closed_by_liaison')
class CaresRegistrationClosedByLiaisonHandler(ActionHandler):
    """Information-only notice to the aquarist, CC'd to the liaison and ADMIN_EMAIL."""

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'to_email', 'aquarist_name', 'club_id', 'liaison_name', 'liaison_email', 'registration_ids'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required CARES close notice payload values: {sorted(missing)}')

    def requires_response(self, action):
        return False

    def build_email_context(self, action, token=None):
        from species.services.cares_update_service import club_for_action
        club = club_for_action(action)
        registrations = list(
            CaresRegistration.objects.filter(pk__in=action.payload['registration_ids']).select_related('species').order_by('species__name')
        )
        species_names = [reg.species.name if reg.species else reg.name for reg in registrations]
        cc = [email for email in (action.payload.get('liaison_email'), settings.ADMIN_EMAIL) if email]
        acronym = club.acronym if club else 'CARES'
        return {
            'action': action,
            'subject': f'{acronym}: CARES registrations closed on your behalf',
            'to_email': action.payload['to_email'],
            'cc': cc,
            'aquarist_name': action.payload['aquarist_name'],
            'liaison_name': action.payload['liaison_name'],
            'club': club,
            'species_names': species_names,
            'admin_email': settings.ADMIN_EMAIL,
            'archive_name': f"CARES close notice to {action.payload['to_email']}",
            'archive_text': (
                f"To: {action.payload['aquarist_name']} <{action.payload['to_email']}>\nCC: {', '.join(cc)}\n"
                f"Closed by club liaison {action.payload['liaison_name']}:\n" + '\n'.join(species_names)
            ),
        }


# ---------------------------------------------------------------------------
# Aquarist Species periodic update (Site 1) - see species/services/species_instance_update_service.py
# ---------------------------------------------------------------------------

def _species_instance_rows(action):
    """Snapshot rows still owned by the payload user, alphabetical, with absolute thumbnail URLs for the email."""
    from species.services.species_instance_update_service import alphabetical, image_url
    instances = alphabetical(SpeciesInstance.objects.filter(
        pk__in=action.payload['species_instance_ids'], user_id=action.payload['user_id'],
    ).select_related('species'))
    return [{'instance': si, 'image_url': image_url(action, si)} for si in instances]


@register('species_instance_update')
class SpeciesInstanceUpdateHandler(ActionHandler):
    """The review page is served by SpeciesInstanceUpdateView, not the generic confirm view."""

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'campaign_id', 'user_id', 'to_email', 'aquarist_name', 'species_instance_ids'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required species update payload values: {sorted(missing)}')

    def get_response_form_class(self, action=None):
        return None

    def requires_response(self, action):
        return True

    def build_email_context(self, action, token=None):
        from species.services.species_instance_update_service import update_page_url
        token = token or action.payload.get('token')
        rows = [row for row in _species_instance_rows(action) if row['instance'].currently_keep]
        species_lines = [
            f"{row['instance'].name}: Young Available {'Yes' if row['instance'].young_available else 'No'}" for row in rows
        ]
        return {
            'action': action,
            'subject': 'Please confirm your aquarist species are up to date',
            'to_email': action.payload['to_email'],
            'aquarist_name': action.payload['aquarist_name'],
            'rows': rows,
            'update_url': update_page_url(action, token) if token else '',
            'expires_at': action.expires_at,
            'message': action.payload.get('message', ''),
            'send_to_user': User.objects.filter(pk=action.payload['user_id']).first(),
            'archive_name': f"Species update request to {action.payload['to_email']} ({action.payload['campaign_id']})",
            # No token URL in the archive
            'archive_text': (
                f"To: {action.payload['aquarist_name']} <{action.payload['to_email']}>\n"
                f"Campaign: {action.payload['campaign_id']}\n\n" + '\n'.join(species_lines)
            ),
        }


@register('species_instance_expired_notice')
class SpeciesInstanceExpiredNoticeHandler(ActionHandler):
    """Information-only notice: these species were marked no longer kept after two unanswered requests."""

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'user_id', 'to_email', 'aquarist_name', 'species_instance_ids', 'expired_on'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required species expired notice payload values: {sorted(missing)}')

    def requires_response(self, action):
        return False

    def build_email_context(self, action, token=None):
        from species.services.species_instance_update_service import aquarist_page_url
        rows = _species_instance_rows(action)
        return {
            'action': action,
            'subject': "We've updated your aquarist species list",
            'to_email': action.payload['to_email'],
            'aquarist_name': action.payload['aquarist_name'],
            'rows': rows,
            'aquarist_url': aquarist_page_url(action),
            'send_to_user': User.objects.filter(pk=action.payload['user_id']).first(),
            'archive_name': f"Species expired notice to {action.payload['to_email']}",
            'archive_text': (
                f"To: {action.payload['aquarist_name']} <{action.payload['to_email']}>\n"
                f"Marked no longer kept on {action.payload['expired_on']} after two unanswered update requests:\n"
                + '\n'.join(row['instance'].name for row in rows)
            ),
        }


@register('species_draft_saved')
class SpeciesDraftSavedHandler(ActionHandler):
    """Information only: a Site 2 Species Admin saved a species draft; sent to every is_admin user on every save."""

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'draft_id', 'to_email', 'recipient_name', 'saver_name', 'species_name', 'review_url'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required species draft payload values: {sorted(missing)}')

    def requires_response(self, action):
        return False

    def build_email_context(self, action, token=None):
        payload = action.payload
        verb = 'for review' if payload.get('first_save') else 'updated'
        subject = f"Species draft {verb}: {payload['species_name']}"
        changes = payload.get('changes') or []
        return {
            'action': action,
            'subject': subject,
            'to_email': payload['to_email'],
            'reply_to': settings.DEFAULT_FROM_EMAIL,
            'payload': payload,
            'changes': changes,
            'send_to_user': action.user,
            'archive_name': f"Species draft notice to {payload['to_email']}",
            'archive_text': (
                f"To: {payload['recipient_name']} <{payload['to_email']}>\n{subject}\n"
                f"Saved by {payload['saver_name']} ({payload.get('family', '')})\n" + '\n'.join(changes)
            ),
        }


@register('species_draft_decided')
class SpeciesDraftDecidedHandler(ActionHandler):
    """Information only: a species draft was approved (published) or rejected; sent to everyone who saved it."""

    def validate_payload(self, payload):
        super().validate_payload(payload)
        required = {'draft_id', 'to_email', 'recipient_name', 'approved', 'species_name'}
        missing = required.difference(payload.keys())
        if missing:
            raise ValueError(f'Missing required species draft payload values: {sorted(missing)}')

    def requires_response(self, action):
        return False

    def build_email_context(self, action, token=None):
        payload = action.payload
        outcome = 'published' if payload['approved'] else 'not approved'
        subject = f"Your species draft was {outcome}: {payload['species_name']}"
        return {
            'action': action,
            'subject': subject,
            'to_email': payload['to_email'],
            'reply_to': settings.DEFAULT_FROM_EMAIL,
            'payload': payload,
            'send_to_user': action.user,
            'archive_name': f"Species draft decision to {payload['to_email']}",
            'archive_text': (
                f"To: {payload['recipient_name']} <{payload['to_email']}>\n{subject}\n"
                + (f"Note: {payload['note']}" if payload.get('note') else '')
            ),
        }
