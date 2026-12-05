"""
Tests for the CARES clarification response: the "needs clarification" (Pending)
status email links to a login-free page where the aquarist edits Species Source
and/or uploads a new photo; saving moves the registration back to Open.
"""
import io
import shutil
import tempfile
from datetime import timedelta

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from pending_actions.models import PendingAction
from species.models import CaresApprover, CaresRegistration, Species, User
from species.services.email_services import send_status_change_email

Status = CaresRegistration.CaresRegistrationStatus


def _photo(name='fish.jpg', color='blue'):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (40, 30), color).save(buf, format='JPEG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/jpeg')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', CELERY_TASK_ALWAYS_EAGER=True,
                   CELERY_TASK_EAGER_PROPAGATES=True, SITE2_URL='http://testserver',
                   DEFAULT_FROM_EMAIL='tracking@example.com', CARES_PENDING_RESPONSE_LINK_DAYS=30)
class CaresClarificationTests(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_root = tempfile.mkdtemp(prefix='speciesnet-test-media-')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.override_media = override_settings(MEDIA_ROOT=self._media_root)
        self.override_media.enable()
        self.approver = User.objects.create_user(username='approver', email='approver@example.com', password='pw')
        self.species = Species.objects.create(name='Xenotoca doadrioi', category='LIV', cares_family='LIV', render_cares=True)
        CaresApprover.objects.create(name='Approver', approver=self.approver, specialty='LIV')
        self.registration = CaresRegistration.objects.create(
            name='Xenotoca doadrioi - Pat', aquarist_name='Pat Keeper', aquarist_email='pat@example.com',
            species=self.species, species_source='Club auction', year_acquired=2024,
            verification_photo=_photo('old.jpg', 'red'), status=Status.PENDING,
            approver_notes='Please send a side view photo.',
        )
        mail.outbox = []

    def tearDown(self):
        self.override_media.disable()

    def send_request(self):
        send_status_change_email(self.registration, 'Your CARES Registration needs clarification',
                                 'Please send a side view photo.')
        action = PendingAction.objects.filter(action_type__slug='cares_status_change').latest('pk')
        return action, reverse('cares_clarification', args=[action.payload['token']])

    # email

    def test_pending_email_links_to_page_and_replies_go_to_site_email(self):
        action, url = self.send_request()
        message = mail.outbox[0]
        self.assertIn('Update my registration', message.body)
        self.assertIn(url, message.body)
        self.assertIn('Replying to this email will not update your registration', message.body)
        self.assertEqual(message.reply_to, ['tracking@example.com'])     # never an approver's address
        self.assertEqual(action.status, PendingAction.Status.PENDING)
        self.assertGreater(action.expires_at, timezone.now() + timedelta(days=29))

    def test_informational_email_has_no_link(self):
        self.registration.status = Status.APPROVED
        self.send_request()
        self.assertNotIn('Update my registration', mail.outbox[0].body)
        self.assertNotIn('cares-clarification', mail.outbox[0].body)

    # page

    def test_get_shows_request_photo_and_source_without_writing(self):
        action, url = self.send_request()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'What the CARES team asked')
        self.assertContains(response, 'Please send a side view photo.')
        self.assertContains(response, self.registration.verification_photo.url)
        self.assertContains(response, 'Club auction')
        self.assertContains(response, 'Send My Update to CARES')
        self.assertContains(response, 'show the fish from a side view')
        self.assertNotContains(response, 'aquarist_email')     # only source and photo are editable
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.status, Status.PENDING)

    def test_source_edit_reopens_and_notifies_approvers(self):
        action, url = self.send_request()
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {'species_source': 'Club auction from breeder J. Smith, F2 line'})
        self.assertContains(response, 'Species Source updated')
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.status, Status.OPEN)
        self.assertEqual(self.registration.species_source, 'Club auction from breeder J. Smith, F2 line')
        action.refresh_from_db()
        self.assertEqual(action.status, PendingAction.Status.COMPLETED)
        self.assertEqual(action.response_data['saves'][0]['old_species_source'], 'Club auction')
        self.assertEqual([m.subject for m in mail.outbox], ['Updated CARES Registration: Xenotoca doadrioi'])
        self.assertEqual(mail.outbox[0].to, ['approver@example.com'])

    def test_new_photo_replaces_current_and_keeps_old_file(self):
        old_name = self.registration.verification_photo.name
        action, url = self.send_request()
        response = self.client.post(url, {'species_source': 'Club auction', 'updated_photo': _photo('side.jpg')})
        self.assertContains(response, 'New photo uploaded')
        self.registration.refresh_from_db()
        self.assertNotEqual(self.registration.verification_photo.name, old_name)
        self.assertTrue(self.registration.verification_photo.storage.exists(old_name))
        self.assertEqual(self.registration.status, Status.OPEN)
        action.refresh_from_db()
        self.assertEqual(action.response_data['saves'][0]['old_photo'], old_name)
        self.assertIsNone(action.response_data['saves'][0]['old_species_source'])

    def test_no_change_is_rejected(self):
        action, url = self.send_request()
        response = self.client.post(url, {'species_source': 'Club auction'})
        self.assertContains(response, 'Please update your Species Source or upload a new photo.')
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.status, Status.PENDING)

    def test_link_reusable_while_open_then_closed_after_decision(self):
        action, url = self.send_request()
        self.client.post(url, {'species_source': 'First answer'})
        self.client.post(url, {'species_source': 'Corrected answer'})
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.species_source, 'Corrected answer')
        action.refresh_from_db()
        self.assertEqual(len(action.response_data['saves']), 2)

        CaresRegistration.objects.filter(pk=self.registration.pk).update(status=Status.APPROVED)
        response = self.client.get(url)
        self.assertContains(response, 'no longer waiting for an update')
        self.client.post(url, {'species_source': 'Too late'})
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.species_source, 'Corrected answer')

    def test_newer_status_email_supersedes_link(self):
        _, old_url = self.send_request()
        _, new_url = self.send_request()
        self.assertContains(self.client.get(old_url), 'no longer waiting for an update')
        self.assertContains(self.client.get(new_url), 'Send My Update to CARES')

    def test_expired_and_bad_links(self):
        action, url = self.send_request()
        PendingAction.objects.filter(pk=action.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.get(url).status_code, 410)
        self.assertEqual(self.client.get(reverse('cares_clarification', args=['not-a-token'])).status_code, 404)

    def test_old_confirm_link_redirects_to_clarification_page(self):
        action, url = self.send_request()
        response = self.client.get(reverse('pending_action_confirm', args=[action.payload['token']]))
        self.assertRedirects(response, url, fetch_redirect_response=False)
