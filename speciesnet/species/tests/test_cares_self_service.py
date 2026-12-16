"""
Tests for CARES Registration Self-Service Update ("CARES Registration Self-Service Update — Requirements.md"):
Registration Lookup requests, the request emails, throttling, read-only rows, and the
per-species Update button on the update pages.
"""
from datetime import timedelta

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from pending_actions.models import PendingAction
from pending_actions.tasks import send_action_email
from species.models import AquaristClub, CaresRegistration, User
from species.services import cares_update_service as service
from species.tests.test_cares_registration_update import CaresUpdateTestCase, Status, _reg

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}


@override_settings(CARES_SELF_REQUEST_THROTTLE_MINUTES=60, CARES_SELF_REQUEST_DECLINED_DAYS=90)
class SelfServiceTestCase(CaresUpdateTestCase):

    def request_action(self, slug, **payload):
        lookups = {f'payload__{key}': value for key, value in payload.items()}
        return PendingAction.objects.filter(action_type__slug=slug, **lookups).order_by('-created_at').first()

    def email_for(self, action):
        mail.outbox = []
        send_action_email(action.id)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        return message, message.body

    def age(self, action, minutes=0, days=0):
        PendingAction.objects.filter(pk=action.pk).update(created_at=timezone.now() - timedelta(minutes=minutes, days=days))


class IndividualRequestTests(SelfServiceTestCase):

    def test_lists_open_statuses_and_recent_declined_not_closed(self):
        listed = [_reg(self.fish_a, 'a@example.com'), _reg(self.fish_b, 'a@example.com', status=Status.EXPIRED)]
        listed += [_reg(self.fish_c, 'a@example.com', status=s) for s in (Status.OPEN, Status.PENDING, Status.RESUBMIT, Status.DECLINED)]
        closed = _reg(self.fish_a, 'a@example.com', status=Status.CLOSED)
        old_declined = _reg(self.fish_b, 'a@example.com', status=Status.DECLINED)
        CaresRegistration.objects.filter(pk=old_declined.pk).update(lastUpdated=timezone.now() - timedelta(days=91))

        result = service.send_self_requests('A@Example.com')
        self.assertEqual(set(result['individual'].payload['registration_ids']), {reg.id for reg in listed})
        self.assertNotIn(closed.id, result['individual'].payload['registration_ids'])
        self.assertEqual(result['liaison'], [])

    def test_email_is_a_full_summary_with_link(self):
        _reg(self.fish_a, 'a@example.com', club=self.club, species_has_spawned=True)
        _reg(self.fish_b, 'a@example.com', status=Status.PENDING)
        action = service.send_self_requests('a@example.com')['individual']
        message, html = self.email_for(action)
        self.assertEqual(message.subject, 'Your CARES registrations')
        self.assertEqual(message.to, ['a@example.com'])
        for text in ('Ptychochromis insolitus', 'Paretroplus menarambo', 'OVAS', 'Pending', 'Approved',
                     'Breeding Group', 'Young Available', 'Last Updated', 'Never', 'Review my registrations',
                     reverse('cares_registration_update', args=[action.payload['token']]), 'once an hour'):
            self.assertIn(text, html)

    def test_nothing_editable_means_no_link(self):
        _reg(self.fish_a, 'a@example.com', status=Status.OPEN)
        action = service.send_self_requests('a@example.com')['individual']
        _, html = self.email_for(action)
        self.assertIn('can be updated here once they are approved', html)
        self.assertNotIn(action.payload['token'], html)
        self.assertNotIn('Review my registrations', html)

    def test_unknown_and_blocked_addresses_get_nothing(self):
        self.assertIsNone(service.send_self_requests('nobody@example.com')['individual'])
        _reg(self.fish_a, 'blocked@example.com')
        User.objects.create_user(username='blocked', email='blocked@example.com', password='x', is_email_blocked=True)
        self.assertTrue(service.send_self_requests('blocked@example.com')['blocked'])
        self.assertFalse(PendingAction.objects.filter(action_type__slug__in=service.REQUEST_SLUGS).exists())


class ThrottleAndSupersedeTests(SelfServiceTestCase):

    def test_one_request_per_hour(self):
        _reg(self.fish_a, 'a@example.com')
        first = service.send_self_requests('a@example.com')['individual']
        again = service.send_self_requests('a@example.com')
        self.assertIsNone(again['individual'])
        self.assertEqual(again['throttled'], [service.KIND_INDIVIDUAL])

        self.age(first, minutes=61)
        second = service.send_self_requests('a@example.com')['individual']
        self.assertIsNotNone(second)
        first.refresh_from_db()
        self.assertEqual(first.status, PendingAction.Status.CANCELLED)

    def test_campaign_link_is_not_cancelled(self):
        _reg(self.fish_a, 'a@example.com')
        self.send_individual()
        campaign = self.individual_action('a@example.com')
        service.send_self_requests('a@example.com')
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, PendingAction.Status.PENDING)

    def test_self_requests_never_count_toward_expiry_or_campaigns(self):
        reg = _reg(self.fish_a, 'a@example.com', requested_days_ago=400)
        action = service.send_self_requests('a@example.com')['individual']
        self.age(action, days=40)
        self.assertIn(reg.id, service.expire_and_close(dry_run=True)['held'])
        self.assertEqual(service.individual_campaigns(), [])


class LiaisonRequestTests(SelfServiceTestCase):

    def setUp(self):
        super().setUp()
        self.club2 = AquaristClub.objects.create(
            name='Second Club', acronym='SC', cares_liaison_name='Lee Liaison', cares_liason_email='Liaison@ovas.example.com')

    def test_own_registrations_and_one_email_per_club(self):
        own = _reg(self.fish_a, 'liaison@ovas.example.com', name='Lee Liaison')
        member = _reg(self.fish_b, 'm@example.com', club=self.club, name='Member One')
        member2 = _reg(self.fish_c, 'm2@example.com', club=self.club2, status=Status.OPEN, name='Member Two')
        _reg(self.fish_c, 'other@example.com', club=self.other_club)

        result = service.send_self_requests('liaison@ovas.example.com')
        self.assertEqual(result['individual'].payload['registration_ids'], [own.id])
        by_club = {action.payload['club_id']: action.payload['registration_ids'] for action in result['liaison']}
        self.assertEqual(by_club, {self.club.id: [member.id], self.club2.id: [member2.id]})

        message, html = self.email_for(result['liaison'][0])
        self.assertIn('club CARES registrations', message.subject)
        self.assertIn('Member One', html)

    def test_liaison_throttle_is_separate(self):
        _reg(self.fish_a, 'liaison@ovas.example.com', name='Lee Liaison')
        _reg(self.fish_b, 'm@example.com', club=self.club)
        service.send_self_requests('liaison@ovas.example.com')
        again = service.send_self_requests('liaison@ovas.example.com')
        self.assertEqual(sorted(again['throttled']), [service.KIND_INDIVIDUAL, service.KIND_LIAISON])

    def test_liaison_page_lists_read_only_rows(self):
        editable = _reg(self.fish_b, 'm@example.com', club=self.club, name='Member One')
        pending = _reg(self.fish_c, 'm@example.com', club=self.club, status=Status.PENDING, name='Member One')
        service.send_self_requests('liaison@ovas.example.com')
        action = self.request_action(service.REQUEST_LIAISON_SLUG, club_id=self.club.id)
        response = self.client.get(self.update_url(action))
        self.assertContains(response, f'name="keep_{editable.id}"')
        self.assertNotContains(response, f'name="keep_{pending.id}"')
        self.assertContains(response, 'Can be updated once approved')


class UpdatePageTests(SelfServiceTestCase):

    def setUp(self):
        super().setUp()
        self.reg_a = _reg(self.fish_a, 'a@example.com')
        self.reg_b = _reg(self.fish_b, 'a@example.com', status=Status.EXPIRED)
        self.pending = _reg(self.fish_c, 'a@example.com', status=Status.PENDING)
        self.action = service.send_self_requests('a@example.com')['individual']
        self.url = self.update_url(self.action)

    def test_page_shows_update_buttons_and_read_only_rows(self):
        response = self.client.get(self.url)
        self.assertContains(response, f'name="only" value="{self.reg_a.id}"')
        self.assertContains(response, f'name="only" value="{self.reg_b.id}"')
        self.assertNotContains(response, f'value="{self.pending.id}"')
        self.assertContains(response, 'Paretroplus menarambo')
        self.assertContains(response, 'Xiphophorus couchianus')
        self.assertContains(response, 'Can be updated once approved')

    def test_row_update_saves_only_that_row(self):
        data = {f'row_{self.reg_a.id}': '1', f'keep_{self.reg_a.id}': 'on', f'bg_{self.reg_a.id}': 'on',
                f'row_{self.reg_b.id}': '1', f'keep_{self.reg_b.id}': 'on', f'ya_{self.reg_b.id}': 'on',
                'only': str(self.reg_a.id)}
        response = self.client.post(self.url, data, **AJAX)
        self.assertEqual(response.json(), {'id': self.reg_a.id, 'closed': False, 'lines': ['Breeding Group: No to Yes']})
        self.reg_a.refresh_from_db()
        self.reg_b.refresh_from_db()
        self.assertTrue(self.reg_a.species_has_spawned)
        self.assertEqual(self.reg_a.last_report_date, timezone.localdate())
        self.assertFalse(self.reg_b.young_available)
        self.assertEqual(self.reg_b.status, Status.EXPIRED)
        self.assertIsNone(self.reg_b.last_report_date)

    def test_row_update_reactivates_and_closes(self):
        response = self.client.post(self.url, {f'row_{self.reg_b.id}': '1', f'keep_{self.reg_b.id}': 'on', 'only': str(self.reg_b.id)}, **AJAX)
        self.assertIn('Reactivated', response.json()['lines'])
        response = self.client.post(self.url, {f'row_{self.reg_a.id}': '1', 'only': str(self.reg_a.id)}, **AJAX)
        self.assertTrue(response.json()['closed'])
        self.reg_a.refresh_from_db()
        self.assertEqual(self.reg_a.status, Status.CLOSED)

    def test_row_update_refuses_read_only_or_foreign_rows(self):
        for reg_id in (self.pending.id, _reg(self.fish_a, 'other@example.com').id):
            response = self.client.post(self.url, {f'row_{reg_id}': '1', 'only': str(reg_id)}, **AJAX)
            self.assertEqual(response.status_code, 400)
        self.pending.refresh_from_db()
        self.assertEqual(self.pending.status, Status.PENDING)
        self.assertEqual(self.client.post(self.url, {'only': 'abc'}).status_code, 404)

    def test_row_update_without_javascript_shows_done_page(self):
        response = self.client.post(self.url, {f'row_{self.reg_a.id}': '1', f'keep_{self.reg_a.id}': 'on',
                                               f'row_{self.reg_b.id}': '1', 'only': str(self.reg_a.id)})
        self.assertEqual(len(response.context['results']), 1)
        self.reg_b.refresh_from_db()
        self.assertEqual(self.reg_b.status, Status.EXPIRED)

    def test_campaign_page_has_update_button_too(self):
        reg = _reg(self.fish_a, 'c@example.com')
        self.send_individual()
        response = self.client.get(self.update_url(self.individual_action('c@example.com')))
        self.assertContains(response, f'name="only" value="{reg.id}"')


class LookupPageTests(SelfServiceTestCase):

    MESSAGE = 'If CARES registrations are linked to this address, an email will be sent.<br>Only one email may be sent per hour.'

    def test_same_message_whatever_happens(self):
        _reg(self.fish_a, 'a@example.com')
        for email in ('a@example.com', 'a@example.com', 'nobody@example.com'):
            response = self.client.post(reverse('registrationLookup'), {'email': email})
            self.assertContains(response, self.MESSAGE, html=False)
            self.assertNotContains(response, 'Ptychochromis insolitus')
        self.assertEqual(PendingAction.objects.filter(action_type__slug=service.REQUEST_INDIVIDUAL_SLUG).count(), 1)
