"""
Tests for the Aquarist Species periodic update feature
("Aquarist Species Periodic Update — Requirements.md"): due rule, campaign,
the login-free review page, nightly expiry and the seeded schedules.
"""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_celery_beat.models import PeriodicTask

from pending_actions.models import ActionType, PendingAction
from pending_actions.services import create_pending_action
from pending_actions.tasks import expire_species_instances_task, run_species_instance_update_campaign, send_action_email
from species.models import Species, SpeciesInstance, User, UserEmail
from species.services import species_instance_update_service as service


def _days_ago(days):
    return timezone.now() - timedelta(days=days)


def _user(username, email=None, **extra):
    user = User.objects.create_user(username=username, email=f'{username}@example.com', password='pw',
                                    first_name=username.title(), **extra)
    if email is not None:     # create_user refuses a blank email
        User.objects.filter(pk=user.pk).update(email=email)
        user.refresh_from_db()
    return user


def _species(name):
    return Species.objects.create(name=name, category='CIC', global_region='AFR')


def _si(user, species, updated_days_ago=200, **extra):
    instance = SpeciesInstance.objects.create(name=extra.pop('name', species.name), user=user, species=species, **extra)
    _backdate(instance, updated_days_ago)
    return instance


def _backdate(instance, days):
    SpeciesInstance.objects.filter(pk=instance.pk).update(lastUpdated=_days_ago(days))
    instance.refresh_from_db()


def _token(action):
    return action.payload['token']


@override_settings(
    SITE_ID=1,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    SITE1_URL='http://testserver',
    PENDING_ACTION_BASE_URL='http://testserver',
    SPECIES_INSTANCE_REVIEW_DAYS=180,
)
class SpeciesUpdateTestCase(TestCase):
    """Common data; Celery email queueing is patched out (most tests only need the actions)."""

    def setUp(self):
        self.apply_async = patch.object(send_action_email, 'apply_async').start()
        self.addCleanup(patch.stopall)
        self.fish_a = _species('Aulonocara jacobfreibergi')
        self.fish_b = _species('Betta macrostoma')
        self.fish_c = _species('Corydoras sterbai')
        self.update_type = ActionType.objects.get(slug=service.UPDATE_SLUG)

    def action_for(self, user):
        return PendingAction.objects.get(action_type__slug=service.UPDATE_SLUG, payload__user_id=user.id,
                                         status__in=[PendingAction.Status.PENDING, PendingAction.Status.COMPLETED])

    def update_url(self, action):
        return reverse('species_instance_update', args=[_token(action)])

    def request(self, user, instances, days_ago):
        """An update request to user covering instances, created days_ago."""
        action, token = create_pending_action(self.update_type, payload={
            'campaign_id': f'test-{days_ago}', 'user_id': user.id, 'to_email': user.email, 'aquarist_name': 'Test',
            'species_instance_ids': [si.id for si in instances], 'site_url': 'http://testserver', 'token': '',
        }, enqueue_email=False)
        PendingAction.objects.filter(pk=action.pk).update(created_at=_days_ago(days_ago))
        return action


class DueRuleTests(SpeciesUpdateTestCase):

    def recipient_ids(self, **kwargs):
        return {r['user'].id for r in service.plan_campaign(**kwargs)['recipients']}

    def test_200_days_is_due_100_is_not(self):
        old = _user('old')
        _si(old, self.fish_a, updated_days_ago=200)
        recent = _user('recent')
        _si(recent, self.fish_a, updated_days_ago=100)
        self.assertEqual(self.recipient_ids(), {old.id})

    @override_settings(SPECIES_INSTANCE_REVIEW_DAYS=300)
    def test_review_days_setting_is_used(self):
        _si(_user('old'), self.fish_a, updated_days_ago=200)
        self.assertEqual(self.recipient_ids(), set())

    def test_not_kept_never_due_or_included(self):
        user = _user('jane')
        _si(user, self.fish_a, updated_days_ago=400, currently_keep=False)
        self.assertEqual(self.recipient_ids(), set())
        _si(user, self.fish_b, updated_days_ago=200)
        recipient = service.plan_campaign()['recipients'][0]
        self.assertEqual([si.species for si in recipient['instances']], [self.fish_b])

    def test_skipped_users_are_counted_by_reason(self):
        for user in (_user('proxy', is_proxy=True), _user('gone', is_active=False), _user('blank', email=''),
                     _user('blocked', is_email_blocked=True)):
            _si(user, self.fish_a)
        plan = service.plan_campaign()
        self.assertEqual(plan['recipient_count'], 0)
        self.assertEqual(plan['skipped'], {'not_selected': 0, 'proxy': 1, 'inactive': 1, 'blank_email': 1,
                                           'email_blocked': 1, 'asked_this_cycle': 0})

    def test_asked_this_cycle_is_not_due_again(self):
        user = _user('jane')
        si = _si(user, self.fish_a, updated_days_ago=400)
        self.request(user, [si], days_ago=100)
        plan = service.plan_campaign()
        self.assertEqual(plan['recipient_count'], 0)
        self.assertEqual(plan['skipped']['asked_this_cycle'], 1)
        PendingAction.objects.update(created_at=_days_ago(190))
        self.assertEqual(self.recipient_ids(), {user.id})

    def test_whole_aquarist_includes_species_not_yet_due(self):
        user = _user('jane')
        _si(user, self.fish_a, updated_days_ago=200)
        _si(user, self.fish_b, updated_days_ago=5)
        plan = service.plan_campaign()
        self.assertEqual(plan['instance_count'], 2)
        self.assertEqual(plan['due_count'], 1)


class CampaignTests(SpeciesUpdateTestCase):

    def setUp(self):
        super().setUp()
        self.staff = _user('staff', is_staff=True)
        self.jane = _user('jane')
        self.bob = _user('bob')
        self.jane_a = _si(self.jane, self.fish_a)
        self.jane_b = _si(self.jane, self.fish_b, updated_days_ago=10)
        _si(self.bob, self.fish_c)

    def test_preview_writes_nothing_and_matches_send(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('speciesInstanceUpdateCampaign'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '2</strong> recipient(s)')
        self.assertContains(response, '3</strong> aquarist species')
        self.assertFalse(PendingAction.objects.exists())
        result = service.send_campaign()
        self.assertEqual(PendingAction.objects.filter(action_type__slug=service.UPDATE_SLUG).count(), 2)
        self.assertEqual(result['instance_count'], 3)

    def test_send_one_action_per_user_sharing_campaign_id(self):
        result = service.send_campaign()
        actions = PendingAction.objects.filter(action_type__slug=service.UPDATE_SLUG)
        self.assertEqual({a.payload['campaign_id'] for a in actions}, {result['campaign_id']})
        jane = self.action_for(self.jane)
        self.assertEqual(jane.payload['species_instance_ids'], [self.jane_a.id, self.jane_b.id])
        self.assertEqual(jane.payload['aquarist_name'], 'Jane')
        self.assertTrue(jane.payload['token'])
        self.assertEqual(self.apply_async.call_count, 2)

    def test_new_request_cancels_earlier_live_links(self):
        service.send_campaign()
        old = self.action_for(self.jane)
        old.status = PendingAction.Status.COMPLETED     # used, still within TTL
        old.save(update_fields=['status'])
        PendingAction.objects.update(created_at=_days_ago(190))   # a cycle later, so jane is due again
        service.send_campaign()
        old.refresh_from_db()
        self.assertEqual(old.status, PendingAction.Status.CANCELLED)
        self.assertEqual(self.client.get(self.update_url(old)).status_code, 410)

    def test_staff_post_sends_and_redirects(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse('speciesInstanceUpdateCampaign'), {'message': 'Hello', 'confirm': 'on'})
        self.assertRedirects(response, reverse('tools2'), fetch_redirect_response=False)
        self.assertEqual(PendingAction.objects.filter(payload__message='Hello').count(), 2)

    def test_post_without_confirm_sends_nothing(self):
        self.client.force_login(self.staff)
        self.client.post(reverse('speciesInstanceUpdateCampaign'), {})
        self.assertFalse(PendingAction.objects.exists())

    def test_non_staff_forbidden(self):
        self.client.force_login(self.jane)
        self.assertEqual(self.client.get(reverse('speciesInstanceUpdateCampaign')).status_code, 403)

    @override_settings(SITE_ID=2)
    def test_unavailable_on_site_2(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse('speciesInstanceUpdateCampaign')).status_code, 404)

    def test_tools2_link_on_site_1_only(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('tools2')), reverse('speciesInstanceUpdateCampaign'))
        with override_settings(SITE_ID=2):
            self.assertNotContains(self.client.get(reverse('tools2')), reverse('speciesInstanceUpdateCampaign'))

    def test_command_email_limit_and_dry_run(self):
        out = StringIO()
        call_command('send_species_instance_update_campaign', '--dry-run', '--email', 'JANE@example.com', stdout=out)
        self.assertIn('1 recipient(s)', out.getvalue())
        self.assertFalse(PendingAction.objects.exists())
        call_command('send_species_instance_update_campaign', '--email', 'jane@example.com', '--email', 'nobody@example.com',
                     stdout=out)
        self.assertEqual(PendingAction.objects.get().payload['user_id'], self.jane.id)
        self.assertIn('nobody@example.com', out.getvalue())

    def test_scheduled_task_matches_manual_campaign(self):
        result = run_species_instance_update_campaign()
        self.assertEqual(result['recipients'], 2)
        self.assertEqual(set(PendingAction.objects.values_list('payload__label', flat=True)), {'scheduled'})

    @override_settings(SITE_ID=2)
    def test_tasks_do_nothing_on_site_2(self):
        self.assertEqual(run_species_instance_update_campaign(), {'skipped': 'site'})
        self.assertEqual(expire_species_instances_task(), {'skipped': 'site'})
        self.assertFalse(PendingAction.objects.exists())

    def test_email_and_archive(self):
        SpeciesInstance.objects.filter(pk=self.jane_a.pk).update(aquarist_species_image='images/test/photo.jpg', young_available=True)
        service.send_campaign()
        action = self.action_for(self.jane)
        send_action_email(action.id)
        message = mail.outbox[0]
        self.assertEqual(message.subject, 'Please confirm your aquarist species are up to date')
        self.assertIn(self.update_url(action), message.body)
        self.assertIn('http://testserver/media/images/test/photo.jpg', message.body)
        self.assertIn('Review my species', message.body)
        self.assertIn('Do not forward this link', message.body)
        archive = UserEmail.objects.get(email_subject=message.subject)
        self.assertEqual(archive.send_to, self.jane)
        self.assertNotIn(_token(action), archive.email_text)
        self.assertIn('Aulonocara jacobfreibergi: Young Available Yes', archive.email_text)
        action.refresh_from_db()
        self.assertEqual(action.status, PendingAction.Status.PENDING)   # waits for the aquarist


class ReviewPageTests(SpeciesUpdateTestCase):

    def setUp(self):
        super().setUp()
        self.jane = _user('jane')
        # created out of alphabetical order on purpose
        self.si_c = _si(self.jane, self.fish_c, have_spawned=True)
        self.si_a = _si(self.jane, self.fish_a, young_available=True)
        self.si_b = _si(self.jane, self.fish_b)
        self.outsider = _si(_user('bob'), self.fish_a)
        service.send_campaign()
        self.action = self.action_for(self.jane)
        self.url = self.update_url(self.action)

    def keep_all(self, **extra):
        data = {f'keep_{si.id}': 'on' for si in (self.si_a, self.si_b, self.si_c)}
        data.update(extra)
        return data

    def test_get_shows_snapshot_rows_alphabetically_and_changes_nothing(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        names = [self.fish_a.name, self.fish_b.name, self.fish_c.name]
        self.assertEqual(sorted(names, key=body.index), names)
        self.assertContains(response, f'name="keep_{self.si_b.id}" aria-label="Still keeping" checked')
        self.assertContains(response, f'name="sp_{self.si_c.id}" aria-label="Spawned" checked disabled')
        self.assertContains(response, f'name="ya_{self.si_a.id}" aria-label="Young available now" checked')
        self.assertNotContains(response, f'name="ya_{self.si_b.id}" aria-label="Young available now" checked')
        self.assertNotContains(response, f'keep_{self.outsider.id}')
        self.action.refresh_from_db()
        self.assertEqual(self.action.status, PendingAction.Status.PENDING)
        self.assertEqual(SpeciesInstance.objects.get(pk=self.si_a.pk).lastUpdated, self.si_a.lastUpdated)

    def test_column_order(self):
        body = self.client.get(self.url).content.decode()
        headers = ['Still keeping</th>', 'Photo</th>', 'Species</th>', 'Spawned</th>', 'Reared fry</th>', 'Young available now</th>']
        self.assertEqual(sorted(headers, key=body.index), headers)

    def test_one_button_with_no_js_label(self):
        response = self.client.get(self.url)
        self.assertContains(response, '>Save and confirm</button>')
        self.assertContains(response, 'Everything is current')
        self.assertContains(response, 'Save changes and confirm the rest')

    def test_no_change_confirms_every_row(self):
        response = self.client.post(self.url, self.keep_all(**{f'ya_{self.si_a.id}': 'on'}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '3 species confirmed as current')
        for old in (self.si_a, self.si_b, self.si_c):
            new = SpeciesInstance.objects.get(pk=old.pk)
            self.assertGreater(new.lastUpdated, old.lastUpdated)
            for field in ('currently_keep', 'young_available', 'have_spawned', 'have_reared_fry', 'name'):
                self.assertEqual(getattr(new, field), getattr(old, field))
        self.action.refresh_from_db()
        self.assertEqual(self.action.status, PendingAction.Status.COMPLETED)
        self.assertEqual(sorted(self.action.response_data['saves'][0]['confirmed']), sorted([self.si_a.id, self.si_b.id, self.si_c.id]))

    def test_young_available_change_and_rest_confirmed(self):
        response = self.client.post(self.url, self.keep_all(**{f'ya_{self.si_a.id}': 'on', f'ya_{self.si_b.id}': 'on'}))
        self.assertContains(response, 'Young available: No to Yes')
        self.assertContains(response, '2 species confirmed as current')
        self.assertTrue(SpeciesInstance.objects.get(pk=self.si_b.pk).young_available)
        change = self.action.__class__.objects.get(pk=self.action.pk).response_data['saves'][0]['changes'][0]
        self.assertEqual(change, {'species_instance_id': self.si_b.id, 'young_available': [False, True]})

    def test_untick_still_keeping(self):
        data = self.keep_all(**{f'ya_{self.si_a.id}': 'on'})
        del data[f'keep_{self.si_c.id}']
        response = self.client.post(self.url, data)
        self.assertContains(response, 'No longer kept')
        si_c = SpeciesInstance.objects.get(pk=self.si_c.pk)
        self.assertFalse(si_c.currently_keep)
        self.assertFalse(si_c.young_available)
        self.assertTrue(si_c.have_spawned)    # kept
        self.assertNotContains(self.client.get(self.url), f'keep_{self.si_c.id}')

    def test_no_longer_kept_clears_young_available_ticked_in_same_submit(self):
        data = self.keep_all(**{f'ya_{self.si_a.id}': 'on'})
        del data[f'keep_{self.si_a.id}']
        self.client.post(self.url, data)
        self.assertFalse(SpeciesInstance.objects.get(pk=self.si_a.pk).young_available)

    def test_spawned_and_reared_turn_on_only(self):
        self.client.post(self.url, self.keep_all(**{f'sp_{self.si_b.id}': 'on', f'rf_{self.si_b.id}': 'on'}))
        si_b = SpeciesInstance.objects.get(pk=self.si_b.pk)
        self.assertTrue(si_b.have_spawned)
        self.assertTrue(si_b.have_reared_fry)
        self.client.post(self.url, self.keep_all())     # sp_/rf_ absent: tries to turn them off
        si_b.refresh_from_db()
        self.assertTrue(si_b.have_spawned)
        self.assertTrue(si_b.have_reared_fry)
        self.assertTrue(SpeciesInstance.objects.get(pk=self.si_c.pk).have_spawned)

    def test_out_of_scope_ids_are_ignored(self):
        bob_before = self.outsider.lastUpdated
        SpeciesInstance.objects.filter(pk=self.si_b.pk).update(user=self.outsider.user)   # reassigned after the email
        self.client.post(self.url, self.keep_all(**{f'ya_{self.outsider.id}': 'on', f'keep_{self.outsider.id}': 'on',
                                                   f'ya_{self.si_b.id}': 'on'}))
        outsider = SpeciesInstance.objects.get(pk=self.outsider.pk)
        self.assertFalse(outsider.young_available)
        self.assertEqual(outsider.lastUpdated, bob_before)
        si_b = SpeciesInstance.objects.get(pk=self.si_b.pk)
        self.assertFalse(si_b.young_available)
        self.assertEqual(si_b.lastUpdated, self.si_b.lastUpdated)

    def test_link_reusable_within_ttl_then_expires(self):
        self.client.post(self.url, self.keep_all())
        self.assertEqual(self.client.post(self.url, self.keep_all(**{f'ya_{self.si_b.id}': 'on'})).status_code, 200)
        self.action.refresh_from_db()
        self.assertEqual(len(self.action.response_data['saves']), 2)
        PendingAction.objects.filter(pk=self.action.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.post(self.url, self.keep_all()).status_code, 410)

    def test_bad_token_is_404(self):
        self.assertEqual(self.client.get(reverse('species_instance_update', args=['not-a-token'])).status_code, 404)
        token = _token(self.action)
        tampered = token[:-2] + ('AA' if not token.endswith('AA') else 'BB')
        self.assertEqual(self.client.get(reverse('species_instance_update', args=[tampered])).status_code, 404)

    def test_cares_token_does_not_open_species_page(self):
        cares_type = ActionType.objects.get(slug='cares_registration_update_individual')
        _, token = create_pending_action(cares_type, payload={
            'campaign_id': 'x', 'recipient_key': 'jane@example.com', 'to_email': 'jane@example.com',
            'aquarist_name': 'Jane', 'registration_ids': [],
        }, enqueue_email=False)
        self.assertEqual(self.client.get(reverse('species_instance_update', args=[token])).status_code, 404)


class ExpiryTests(SpeciesUpdateTestCase):

    def setUp(self):
        super().setUp()
        self.jane = _user('jane')
        self.si_a = _si(self.jane, self.fish_a, updated_days_ago=400, have_spawned=True, young_available=True)
        self.si_b = _si(self.jane, self.fish_b, updated_days_ago=400)

    def expired(self, instance):
        return not SpeciesInstance.objects.get(pk=instance.pk).currently_keep

    def notices(self):
        return PendingAction.objects.filter(action_type__slug=service.EXPIRED_NOTICE_SLUG)

    def test_two_requests_newer_31_days_old_expires(self):
        self.request(self.jane, [self.si_a, self.si_b], 210)
        self.request(self.jane, [self.si_a, self.si_b], 31)
        result = service.expire_unconfirmed()
        self.assertEqual(sorted(result['expired']), sorted([self.si_a.id, self.si_b.id]))
        si_a = SpeciesInstance.objects.get(pk=self.si_a.pk)
        self.assertFalse(si_a.currently_keep)
        self.assertFalse(si_a.young_available)
        self.assertTrue(si_a.have_spawned)
        notice = self.notices().get()        # one notice listing both
        self.assertEqual(sorted(notice.payload['species_instance_ids']), sorted([self.si_a.id, self.si_b.id]))

    def test_one_request_or_recent_second_request_does_not_expire(self):
        self.request(self.jane, [self.si_a], 210)
        service.expire_unconfirmed()
        self.assertFalse(self.expired(self.si_a))
        self.request(self.jane, [self.si_a], 29)
        service.expire_unconfirmed()
        self.assertFalse(self.expired(self.si_a))
        self.assertFalse(self.notices().exists())

    def test_save_after_first_request_restarts_count(self):
        self.request(self.jane, [self.si_a, self.si_b], 210)
        _backdate(self.si_a, 100)           # e.g. a log entry saved the instance
        self.request(self.jane, [self.si_a, self.si_b], 31)
        result = service.expire_unconfirmed()
        self.assertEqual(result['expired'], [self.si_b.id])
        self.assertFalse(self.expired(self.si_a))

    def test_never_asked_never_expires(self):
        _si(_user('quiet'), self.fish_c, updated_days_ago=900)
        self.assertEqual(service.expire_unconfirmed()['expired'], [])

    def test_requests_to_previous_owner_do_not_count(self):
        self.request(self.jane, [self.si_a], 210)
        self.request(self.jane, [self.si_a], 31)
        SpeciesInstance.objects.filter(pk=self.si_a.pk).update(user=_user('bob'))
        self.assertEqual(service.expire_unconfirmed()['expired'], [])

    def test_one_notice_per_user_per_run(self):
        bob = _user('bob')
        bob_si = _si(bob, self.fish_c, updated_days_ago=400)
        carol_si = _si(_user('carol'), self.fish_c, updated_days_ago=400)
        for user, instances in ((self.jane, [self.si_a, self.si_b]), (bob, [bob_si])):
            self.request(user, instances, 210)
            self.request(user, instances, 31)
        service.expire_unconfirmed()
        self.assertEqual(sorted(self.notices().values_list('payload__user_id', flat=True)), sorted([self.jane.id, bob.id]))
        self.assertFalse(self.expired(carol_si))
        self.assertEqual(service.expire_unconfirmed()['notices'], 0)   # nothing new the next night

    def test_notice_email(self):
        self.request(self.jane, [self.si_a, self.si_b], 210)
        self.request(self.jane, [self.si_a, self.si_b], 31)
        service.expire_unconfirmed()
        notice = self.notices().get()
        send_action_email(notice.id)
        message = mail.outbox[0]
        self.assertEqual(message.subject, "We've updated your aquarist species list")
        self.assertIn("We asked twice whether these species are still in your fish room", message.body)
        self.assertIn(f"http://testserver{reverse('aquarist', args=[self.jane.id])}", message.body)
        self.assertIn(self.fish_b.name, message.body)
        notice.refresh_from_db()
        self.assertEqual(notice.status, PendingAction.Status.COMPLETED)   # information only

    def test_dry_run_changes_and_sends_nothing(self):
        self.request(self.jane, [self.si_a], 210)
        self.request(self.jane, [self.si_a], 31)
        out = StringIO()
        call_command('expire_species_instances', '--dry-run', stdout=out)
        self.assertIn('[DRY-RUN] Expired 1', out.getvalue())
        self.assertFalse(self.expired(self.si_a))
        self.assertFalse(self.notices().exists())

    def test_migration_seeds_disabled_schedules_and_action_types(self):
        names = ['Aquarist Species update campaign (monthly)', 'Aquarist Species: expire unconfirmed (nightly)']
        tasks = PeriodicTask.objects.filter(name__in=names)
        self.assertEqual(tasks.count(), 2)
        self.assertFalse(tasks.filter(enabled=True).exists())
        self.assertEqual(tasks.get(name=names[0]).crontab.day_of_month, '1')
        for slug in (service.UPDATE_SLUG, service.EXPIRED_NOTICE_SLUG):
            self.assertTrue(ActionType.objects.filter(slug=slug, is_active=True).exists())
        self.assertEqual(ActionType.objects.get(slug=service.UPDATE_SLUG).default_ttl_hours, 720)


class OverviewTests(SpeciesUpdateTestCase):

    def setUp(self):
        super().setUp()
        self.staff = _user('staff', is_staff=True)
        self.ready = _user('ready')
        _si(self.ready, self.fish_a, updated_days_ago=300)
        _si(self.ready, self.fish_b, updated_days_ago=10)
        self.asked = _user('asked')
        self.asked_si = _si(self.asked, self.fish_a, updated_days_ago=400)
        self.request(self.asked, [self.asked_si], 50)
        self.expiring = _user('expiring')
        self.expiring_si = _si(self.expiring, self.fish_c, updated_days_ago=400)
        self.request(self.expiring, [self.expiring_si], 200)
        self.request(self.expiring, [self.expiring_si], 10)
        self.blocked = _user('blocked', is_email_blocked=True)
        _si(self.blocked, self.fish_a)
        _si(_user('recent'), self.fish_a, updated_days_ago=20)      # nothing due: not listed
        self.url = reverse('speciesInstanceUpdates')

    def rows(self):
        return {row['user'].username: row for row in service.update_overview()}

    def test_rows_and_bands(self):
        rows = self.rows()
        self.assertEqual(set(rows), {'ready', 'asked', 'expiring', 'blocked'})
        self.assertEqual(rows['ready']['band'], service.BAND_READY)
        self.assertTrue(rows['ready']['can_ask'])
        self.assertEqual((rows['ready']['kept_count'], rows['ready']['due_count']), (2, 1))
        self.assertEqual(rows['asked']['band'], service.BAND_ASKED)
        self.assertEqual(rows['asked']['unanswered_requests'], 1)
        self.assertEqual(rows['asked']['last_request_status'], 'No response yet')
        self.assertFalse(rows['asked']['can_ask'])
        self.assertEqual(rows['expiring']['band'], service.BAND_EXPIRING)
        self.assertEqual(rows['expiring']['expires_on'], timezone.localdate(_days_ago(10) + timedelta(days=30)))
        self.assertEqual(rows['blocked']['band'], service.BAND_CANNOT_EMAIL)
        self.assertEqual(rows['blocked']['skip_reason'], 'email blocked')

    def test_expiry_date_matches_expire_task(self):
        PendingAction.objects.filter(payload__user_id=self.expiring.id).update(created_at=_days_ago(31))
        self.assertLessEqual(self.rows()['expiring']['expires_on'], timezone.localdate())
        self.assertEqual(service.expire_unconfirmed()['expired'], [self.expiring_si.id])

    def test_page_shows_checkbox_only_for_askable_aquarists(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="email" value="ready@example.com"')
        for email in ('asked@example.com', 'expiring@example.com', 'blocked@example.com'):
            self.assertNotContains(response, f'name="email" value="{email}"')
        self.assertContains(response, f'action="{reverse("speciesInstanceUpdateCampaign")}"')
        self.assertFalse(PendingAction.objects.filter(created_at__gt=_days_ago(1)).exists())

    def test_filters_and_search(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url, {'band': service.BAND_EXPIRING})
        self.assertContains(response, '1 aquarist(s)')
        self.assertContains(response, 'expiring@example.com')
        response = self.client.get(self.url, {'q': 'BLOCK', 'sort': 'aquarist'})
        self.assertContains(response, '1 aquarist(s)')

    def test_selected_aquarists_become_a_limited_send(self):
        self.client.force_login(self.staff)
        preview = self.client.get(reverse('speciesInstanceUpdateCampaign'), {'email': ['ready@example.com']})
        self.assertContains(preview, '1</strong> recipient(s)')
        self.assertContains(preview, 'Limited to 1 selected aquarist(s)')
        self.client.post(reverse('speciesInstanceUpdateCampaign'), {'email': ['ready@example.com'], 'confirm': 'on'})
        action = self.action_for(self.ready)
        self.assertTrue(action.payload['limited'])
        self.assertEqual(PendingAction.objects.filter(payload__campaign_id=action.payload['campaign_id']).count(), 1)
        self.assertEqual(self.rows()['ready']['band'], service.BAND_ASKED)

    def test_staff_only_and_site_1_only(self):
        self.client.force_login(self.ready)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.staff)
        with override_settings(SITE_ID=2):
            self.assertEqual(self.client.get(self.url).status_code, 404)
            self.assertNotContains(self.client.get(reverse('tools2')), self.url)
        self.assertContains(self.client.get(reverse('tools2')), self.url)
