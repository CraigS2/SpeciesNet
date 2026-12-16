import logging

from django.contrib.auth import get_user_model, login
from django.contrib.auth.forms import SetPasswordForm
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic.edit import FormView

from .models import PendingAction
from .registry import get_handler_for_action_type
from .tokens import PendingActionTokenExpired, PendingActionTokenInvalid, hash_token, load_signed_token

logger = logging.getLogger(__name__)

User = get_user_model()


class PendingActionConfirmView(FormView):
    template_name = 'pending_actions/confirm.html'
    success_url = reverse_lazy('pending_action_confirmation_complete')

    def dispatch(self, request, *args, **kwargs):
        self.token = kwargs.get('token')
        try:
            payload = load_signed_token(self.token, max_age=None)
        except PendingActionTokenExpired:
            return render(request, 'pending_actions/expired.html', status=410)
        except PendingActionTokenInvalid:
            raise Http404('Invalid action link.')

        self.action = get_object_or_404(PendingAction.objects.select_related('action_type', 'user'), pk=payload.get('action_id'))
        ttl_seconds = self.action.action_type.default_ttl_hours * 3600
        try:
            load_signed_token(self.token, max_age=ttl_seconds)
        except PendingActionTokenExpired:
            if self.action.status == PendingAction.Status.PENDING:
                self.action.status = PendingAction.Status.EXPIRED
                self.action.save(update_fields=['status'])
            return render(request, 'pending_actions/expired.html', {'action': self.action}, status=410)
        except PendingActionTokenInvalid:
            raise Http404('Invalid action link.')

        if self.action.token_hash != hash_token(self.token):
            raise Http404('Invalid action link.')
        if self.action.status == PendingAction.Status.COMPLETED:
            return render(request, 'pending_actions/already_used.html', {'action': self.action}, status=409)
        if self.action.status == PendingAction.Status.EXPIRED or self.action.expires_at <= timezone.now():
            if self.action.status == PendingAction.Status.PENDING:
                self.action.status = PendingAction.Status.EXPIRED
                self.action.save(update_fields=['status'])
            return render(request, 'pending_actions/expired.html', {'action': self.action}, status=410)
        if self.action.status != PendingAction.Status.PENDING:
            return render(request, 'pending_actions/already_used.html', {'action': self.action}, status=409)

        if self.action.action_type.slug == 'cares_status_change':
            # Clarification requests have their own page (links sent before it existed land here)
            from species.services.cares_clarification_service import link_registration
            if link_registration(self.action) is not None:
                return redirect('cares_clarification', token=self.token)

        self.handler = get_handler_for_action_type(self.action.action_type)
        return super().dispatch(request, *args, **kwargs)

    def get_form_class(self):
        form_class = self.handler.get_response_form_class(self.action)
        if form_class is None:
            raise Http404('This action does not accept responses.')
        return form_class

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        # Ensure uploaded files (e.g. an updated verification photo) reach the form.
        if self.request.method in ('POST', 'PUT'):
            kwargs['files'] = self.request.FILES
        if self.action.action_type.slug == 'bap_notes_required':
            kwargs['missing_fields'] = self.action.payload.get('missing_fields', [])
        return kwargs

    def get_template_names(self):
        if self.action.action_type.slug == 'bap_notes_required':
            return ['species/notesRequiredForm.html']
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['action'] = self.action
        context['email_context'] = self.handler.build_email_context(self.action, token=self.token)
        return context

    def form_valid(self, form):
        self.action.status = PendingAction.Status.COMPLETED
        self.action.responded_at = timezone.now()
        self.action.response_data = {k: v for k, v in form.cleaned_data.items() if k != 'updated_photo'}
        self.action.save(update_fields=['status', 'responded_at', 'response_data'])
        self.handler.on_completed(self.action, form.cleaned_data, request=self.request)
        return render(self.request, 'pending_actions/completed.html', {'action': self.action})


def pending_action_confirmation_complete(request):
    return render(request, 'pending_actions/completed.html')

class ProxyActivationView(FormView):
    """
    Handles the proxy account activation flow.

    GET  — validate token, render set-password form.
    POST — set password, activate user, log them in, redirect to home.

    This is intentionally separate from PendingActionConfirmView because the
    activation flow needs to log the user in and redirect, not render a static
    'completed' page.  It uses the same token validation and PendingAction
    state machine; it simply takes over the final step.
    """

    template_name = 'pending_actions/proxy_activate.html'

    def _load_action(self, token):
        """Validate token and load the PendingAction, raising Http404 or rendering error on failure."""
        try:
            payload = load_signed_token(token, max_age=None)
        except PendingActionTokenExpired:
            return None, 'expired'
        except PendingActionTokenInvalid:
            return None, 'invalid'

        action = PendingAction.objects.select_related('action_type', 'user').filter(
            pk=payload.get('action_id'),
            action_type__slug='proxy_user_invite',
        ).first()
        if action is None:
            return None, 'invalid'

        if action.token_hash != hash_token(token):
            return None, 'invalid'

        ttl_seconds = action.action_type.default_ttl_hours * 3600
        try:
            load_signed_token(token, max_age=ttl_seconds)
        except PendingActionTokenExpired:
            if action.status == PendingAction.Status.PENDING:
                action.status = PendingAction.Status.EXPIRED
                action.save(update_fields=['status'])
            return action, 'expired'

        if action.status == PendingAction.Status.COMPLETED:
            return action, 'already_used'
        if action.status == PendingAction.Status.EXPIRED or action.expires_at <= timezone.now():
            if action.status == PendingAction.Status.PENDING:
                action.status = PendingAction.Status.EXPIRED
                action.save(update_fields=['status'])
            return action, 'expired'
        if action.status != PendingAction.Status.PENDING:
            return action, 'already_used'

        return action, 'ok'

    def dispatch(self, request, *args, **kwargs):
        self.token = kwargs.get('token')
        self.action, self.status = self._load_action(self.token)

        if self.status == 'invalid':
            raise Http404('Invalid activation link.')
        if self.status == 'expired':
            return render(request, 'pending_actions/expired.html', {'action': self.action}, status=410)
        if self.status == 'already_used':
            return render(request, 'pending_actions/already_used.html', {'action': self.action}, status=409)

        self.proxy_user = self.action.user
        if self.proxy_user is None or not self.proxy_user.is_proxy:
            raise Http404('Invalid activation link.')

        return super().dispatch(request, *args, **kwargs)

    def get_form_class(self):
        return SetPasswordForm

    def get_form(self, form_class=None):
        if form_class is None:
            form_class = self.get_form_class()
        return form_class(self.proxy_user, **self.get_form_kwargs())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['action'] = self.action
        context['club_name'] = self.action.payload.get('club_name', '')
        return context

    def form_valid(self, form):
        # Set the password and activate the account
        form.save()
        self.proxy_user.is_active = True
        self.proxy_user.save(update_fields=['is_active'])

        # Mark the PendingAction as completed
        self.action.status = PendingAction.Status.COMPLETED
        self.action.responded_at = timezone.now()
        self.action.save(update_fields=['status', 'responded_at'])

        # Log the user in directly via Django's ModelBackend (bypasses allauth)
        login(self.request, self.proxy_user, backend='django.contrib.auth.backends.ModelBackend')

        logger.info(
            'Proxy account activated: user_id=%s email=%s club_id=%s',
            self.proxy_user.pk,
            self.proxy_user.email,
            self.action.payload.get('club_id'),
        )
        return redirect('home')


# Invite emails whose 'No thanks' link records a club contact opt-out.
OPT_OUT_ACTION_SLUGS = ('bap_join_invite', 'proxy_user_invite')


class ClubInviteOptOutView(View):
    """
    'No thanks, stop inviting me' link from a club invitation email.

    GET shows a confirmation page; only POST records the opt-out, so email
    link scanners that prefetch URLs can't opt someone out by accident.

    Unlike PendingActionConfirmView this ignores the action's status and
    TTL: informational invites are marked COMPLETED as soon as they're sent,
    and a 'stop emailing me' request should keep working long after the
    invite itself has expired. The signature and stored token hash are
    still checked, so only the recipient's own link works.
    """

    template_name = 'pending_actions/opt_out_confirm.html'
    done_template_name = 'pending_actions/opt_out_done.html'

    def dispatch(self, request, *args, **kwargs):
        from species.models import AquaristClub

        token = kwargs.get('token')
        try:
            payload = load_signed_token(token, max_age=None)
        except (PendingActionTokenExpired, PendingActionTokenInvalid):
            raise Http404('Invalid link.')

        self.action = PendingAction.objects.select_related('action_type', 'user').filter(
            pk=payload.get('action_id'), action_type__slug__in=OPT_OUT_ACTION_SLUGS,
        ).first()
        if self.action is None or self.action.token_hash != hash_token(token) or self.action.user is None:
            raise Http404('Invalid link.')

        self.club = AquaristClub.objects.filter(pk=self.action.payload.get('club_id')).first()
        if self.club is None:
            raise Http404('Invalid link.')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, {'club': self.club})

    def post(self, request, *args, **kwargs):
        from species.services.contact_filter_service import opt_out
        opt_out(self.club, self.action.user)
        return render(request, self.done_template_name, {'club': self.club})


class CaresRegistrationUpdateView(View):
    """
    Login-free CARES registration update page (individual aquarist or club liaison).

    The token is the credential. Unlike PendingActionConfirmView, a COMPLETED
    action is still accepted while it's within its TTL, so the recipient can
    come back and correct a save. CANCELLED (superseded by a newer campaign)
    and EXPIRED actions show the expired page. GET never writes.
    """

    TEMPLATES = {
        'cares_registration_update_individual': 'pending_actions/cares_update_individual.html',
        'cares_registration_update_liaison': 'pending_actions/cares_update_liaison.html',
        # self-service requests from the Registration Lookup page use the same pages
        'cares_registration_request_individual': 'pending_actions/cares_update_individual.html',
        'cares_registration_request_liaison': 'pending_actions/cares_update_liaison.html',
    }
    done_template_name = 'pending_actions/cares_update_done.html'

    def _load_action(self, token):
        try:
            payload = load_signed_token(token, max_age=None)
        except PendingActionTokenExpired:
            return None, 'expired'
        except PendingActionTokenInvalid:
            return None, 'invalid'

        action = PendingAction.objects.select_related('action_type').filter(
            pk=payload.get('action_id'), action_type__slug__in=self.TEMPLATES.keys(),
        ).first()
        if action is None or action.token_hash != hash_token(token):
            return None, 'invalid'

        try:
            load_signed_token(token, max_age=action.action_type.default_ttl_hours * 3600)
        except PendingActionTokenExpired:
            action.mark_expired()
            return action, 'expired'

        if action.status in (PendingAction.Status.EXPIRED, PendingAction.Status.CANCELLED):
            return action, 'expired'
        if action.expires_at <= timezone.now():
            action.mark_expired()
            return action, 'expired'
        return action, 'ok'

    def dispatch(self, request, *args, **kwargs):
        self.action, status = self._load_action(kwargs.get('token'))
        if status == 'invalid':
            raise Http404('Invalid link.')
        if status == 'expired':
            return render(request, 'pending_actions/expired.html', {'action': self.action}, status=410)
        return super().dispatch(request, *args, **kwargs)

    def _context(self, registrations, read_only=()):
        from django.conf import settings
        from species.services.cares_update_service import LIAISON_PAGE_SLUGS, REQUEST_SLUGS, club_for_action, review_anchor

        today = timezone.localdate()
        rows = []
        for reg in registrations:
            anchor = review_anchor(reg)
            rows.append({
                'registration': reg,
                'is_expired': reg.status == reg.CaresRegistrationStatus.EXPIRED,
                'months_since_review': ((today - anchor).days // 30) if anchor else None,
            })
        read_only_rows = [{'registration': reg, 'read_only': True} for reg in read_only]
        context = {
            'action': self.action,
            'payload': self.action.payload,
            'rows': rows,
            'read_only_rows': read_only_rows,
            'on_request': self.action.action_type.slug in REQUEST_SLUGS,
            'admin_email': settings.ADMIN_EMAIL,
        }
        if self.action.action_type.slug in LIAISON_PAGE_SLUGS:
            members = {}
            for row in rows + read_only_rows:
                reg = row['registration']
                key = (reg.aquarist_email or '').strip().lower()
                member = members.setdefault(key, {'aquarist_name': reg.aquarist_name, 'aquarist_email': reg.aquarist_email, 'rows': []})
                member['rows'].append(row)
            member_list = sorted(members.values(), key=lambda m: m['aquarist_name'].lower())
            for member in member_list:
                member['oldest_months'] = max((r.get('months_since_review') or 0) for r in member['rows'])
                member['editable_count'] = sum(1 for r in member['rows'] if not r.get('read_only'))
            context.update({
                'club': club_for_action(self.action),
                'members': member_list,
                'start_expanded': len(member_list) <= 10,
            })
        return context

    def get(self, request, *args, **kwargs):
        from species.services.cares_update_service import allowed_registrations, read_only_registrations
        context = self._context(allowed_registrations(self.action), read_only_registrations(self.action))
        return render(request, self.TEMPLATES[self.action.action_type.slug], context)

    def post(self, request, *args, **kwargs):
        from django.conf import settings
        from species.services.cares_update_service import allowed_registrations, apply_registration_updates
        # a row's Update button saves only that row ('only' = its registration id)
        only = request.POST.get('only', '')
        only_id = int(only) if only.isdigit() else None
        if only and only_id is None:
            raise Http404('Unknown registration.')
        results = apply_registration_updates(self.action, allowed_registrations(self.action), request.POST, only_id=only_id)
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            if not results:
                return JsonResponse({'error': 'This registration can no longer be updated on this link.'}, status=400)
            result = results[0]
            return JsonResponse({
                'id': result['registration'].id,
                'closed': result['registration'].status == result['registration'].CaresRegistrationStatus.CLOSED,
                'lines': result['lines'],
            })
        context = {
            'action': self.action,
            'results': results,
            'admin_email': settings.ADMIN_EMAIL,
            'update_again_url': request.path,
        }
        return render(request, self.done_template_name, context)


class SpeciesInstanceUpdateView(CaresRegistrationUpdateView):
    """
    Login-free Aquarist Species review page (Site 1). Same token rules as the
    CARES update pages: COMPLETED is accepted within the TTL so the aquarist can
    correct a save; CANCELLED (superseded) and EXPIRED show the expired page.
    GET never writes.
    """

    TEMPLATES = {'species_instance_update': 'pending_actions/species_instance_update.html'}
    done_template_name = 'pending_actions/species_instance_update_done.html'

    def get(self, request, *args, **kwargs):
        from species.services.species_instance_update_service import allowed_instances
        context = {
            'action': self.action,
            'payload': self.action.payload,
            'instances': allowed_instances(self.action),
        }
        return render(request, self.TEMPLATES[self.action.action_type.slug], context)

    def post(self, request, *args, **kwargs):
        from species.services.species_instance_update_service import allowed_instances, apply_species_instance_updates
        results = apply_species_instance_updates(self.action, allowed_instances(self.action), request.POST)
        context = {
            'action': self.action,
            'payload': self.action.payload,
            'changed': [result for result in results if result['changed']],
            'confirmed_count': sum(1 for result in results if not result['changed']),
            'update_again_url': request.path,
        }
        return render(request, self.done_template_name, context)


class CaresClarificationView(View):
    """
    Login-free response page for a CARES "needs clarification" (Pending) email.
    The aquarist edits Species Source and/or uploads a new photo; saving moves the
    registration back to Open. The link can be reused to correct a save until it
    expires, an approver decides, or a newer status email supersedes it. GET never writes.
    """

    template_name = 'pending_actions/cares_clarification.html'
    done_template_name = 'pending_actions/cares_clarification_done.html'

    def _load_action(self, token):
        try:
            payload = load_signed_token(token, max_age=None)
        except (PendingActionTokenExpired, PendingActionTokenInvalid):
            return None, 'invalid'
        action = PendingAction.objects.select_related('action_type').filter(
            pk=payload.get('action_id'), action_type__slug='cares_status_change',
        ).first()
        if action is None or action.token_hash != hash_token(token):
            return None, 'invalid'
        # Lifetime comes from expires_at: clarification links outlive the action type's default TTL
        if action.status in (PendingAction.Status.EXPIRED, PendingAction.Status.CANCELLED):
            return action, 'expired'
        if action.expires_at <= timezone.now():
            action.mark_expired()
            return action, 'expired'
        return action, 'ok'

    def dispatch(self, request, *args, **kwargs):
        from django.conf import settings
        from species.services.cares_clarification_service import link_registration

        self.action, status = self._load_action(kwargs.get('token'))
        if status == 'invalid':
            raise Http404('Invalid link.')
        if status == 'expired':
            return render(request, 'pending_actions/expired.html', {'action': self.action}, status=410)
        self.registration = link_registration(self.action)
        self.admin_email = settings.ADMIN_EMAIL
        if self.registration is None:
            return render(request, self.template_name, {'action': self.action, 'admin_email': self.admin_email})
        return super().dispatch(request, *args, **kwargs)

    def _form(self, data=None, files=None):
        from .forms import CaresClarificationResponseForm
        return CaresClarificationResponseForm(data, files, current_source=self.registration.species_source)

    def _render(self, request, form):
        registration = self.registration
        context = {
            'action': self.action,
            'registration': registration,
            'species_name': registration.species.name if registration.species else registration.name,
            'request_body': self.action.payload.get('body', ''),
            'form': form,
            'admin_email': self.admin_email,
        }
        return render(request, self.template_name, context)

    def get(self, request, *args, **kwargs):
        return self._render(request, self._form())

    def post(self, request, *args, **kwargs):
        from pillow_heif import register_heif_opener
        from species.services.cares_clarification_service import apply_clarification

        register_heif_opener()   # accept iPhone HEIC photos, as the registration form does
        form = self._form(request.POST, request.FILES)
        if not form.is_valid():
            return self._render(request, form)
        lines = apply_clarification(self.action, self.registration, form.cleaned_data['species_source'],
                                    form.cleaned_data.get('updated_photo'), request)
        context = {
            'registration': self.registration,
            'species_name': self.registration.species.name if self.registration.species else self.registration.name,
            'lines': lines,
            'update_again_url': request.path,
            'admin_email': self.admin_email,
        }
        return render(request, self.done_template_name, context)
