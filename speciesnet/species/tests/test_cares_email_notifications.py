import shutil
import tempfile

from django.conf import settings
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.test import override_settings

from pending_actions.tasks import send_action_email
from species.asn_tools.asn_cares_tools import get_notification_approvers
from species.models import AquaristClub, CaresApprover, CaresRegistration, Species, SpeciesCollectionLocation, User, UserEmail
from species.services.email_services import send_new_registration_notification, send_status_change_email, send_registration_summary_email
from species.views.views_cares import _is_status_change_notification_transition


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True, SITE2_URL='http://testserver')
class CaresEmailNotificationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_root = tempfile.mkdtemp(prefix='speciesnet-test-media-')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.override_media = override_settings(MEDIA_ROOT=self._media_root, DEFAULT_FROM_EMAIL='caresspecies@gmail.com')
        self.override_media.enable()

        self.factory = RequestFactory()
        self.staff_user = User.objects.create_superuser(
            email='staff@example.com',
            username='staffuser',
            password='testpass123',
        )
        self.approver_user = User.objects.create_user(
            email='approver@example.com',
            username='approver1',
            password='testpass123',
        )
        self.udf_user = User.objects.create_user(
            email='udf@example.com',
            username='udfapprover',
            password='testpass123',
        )
        self.species = Species.objects.create(
            name='Julidochromis marksmithi',
            category='CIC',
            cares_family='CIC',
            cares_classification='CVUL',
            render_cares=True,
            created_by=self.staff_user,
        )
        CaresApprover.objects.create(name='Family Approver', approver=self.approver_user, specialty='CIC')
        CaresApprover.objects.create(name='Undefined Approver', approver=self.udf_user, specialty='UDF')
        CaresApprover.objects.create(name='No Email Approver', approver=None, specialty='CIC')
        self.collection_location = SpeciesCollectionLocation.objects.create(
            species=self.species,
            name='Lake Tanganyika',
        )

        self.registration = CaresRegistration.objects.create(
            name='Julidochromis marksmithi - Aquarist',
            aquarist_name='Aquarist One',
            aquarist_email='aquarist@example.com',
            species=self.species,
            collection_location=self.collection_location,
            species_source='Club swap',
            year_acquired=2024,
            verification_photo=SimpleUploadedFile('verify.jpg', b'fake-image-content', content_type='image/jpeg'),
            species_has_spawned=True,
            young_available=False,
            offspring_shared=3,
            status=CaresRegistration.CaresRegistrationStatus.OPEN,
        )
        mail.outbox = []

    def tearDown(self):
        self.override_media.disable()

    def test_get_notification_approvers_matches_family_and_udf(self):
        approvers = list(get_notification_approvers(self.species))
        self.assertEqual(len(approvers), 3)
        specialties = sorted([a.specialty for a in approvers])
        self.assertEqual(specialties, ['CIC', 'CIC', 'UDF'])

    def test_send_new_registration_notification_fanout_and_logs(self):
        request = self.factory.get('/registerCaresSpecies/1/')
        #send_new_registration_notification(self.registration, request)
        send_new_registration_notification(self.registration)

        self.assertEqual(len(mail.outbox), 2)
        recipients = sorted([msg.to[0] for msg in mail.outbox])
        self.assertEqual(recipients, ['approver@example.com', 'udf@example.com'])
        self.assertEqual(UserEmail.objects.count(), 2)
        self.assertTrue(
            UserEmail.objects.filter(send_to=self.approver_user, email_subject__contains='New CARES Registration').exists()
        )

    def test_send_status_change_email_sets_reply_to_and_logs(self):
        sent = send_status_change_email(
            self.registration,
            'Status Update',
            'Your registration was approved.',
        )
        self.assertTrue(sent)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['aquarist@example.com'])
        self.assertEqual(mail.outbox[0].reply_to, [settings.DEFAULT_FROM_EMAIL])
        self.assertNotIn('Update my registration', mail.outbox[0].body)    # informational: no link
        self.assertTrue(UserEmail.objects.filter(send_to=None, email_subject='Status Update').exists())

    def test_status_change_email_shows_literal_quotes_but_still_escapes_markup(self):
        """
        Regression test: straight quotes (now common in species names per
        PASS1_SCOPE.md's normalization) must render as literal ' characters,
        not &#x27;. Covers both render layers - the plain-text body template
        (species/cares/email_status_change_body.html, must have autoescape
        off) and pending_actions/handlers.py's CaresStatusChangeHandler,
        which must escape & < > (real injection risk from free-text
        approver_notes) but leave quotes alone.
        """
        self.species.name = "Haplochromis sp. 'kenya gold'"
        self.species.save()
        self.registration.approver_notes = "Great fish! <script>alert(1)</script> & good luck."
        self.registration.save(update_fields=['approver_notes'])

        from django.template.loader import render_to_string
        body = render_to_string(
            'species/cares/email_status_change_body.html',
            {'registration': self.registration, 'status_label': 'Approved',
             'species_name': self.species.name},
        ).strip()

        sent = send_status_change_email(self.registration, 'Status Update', body)
        self.assertTrue(sent)
        rendered = mail.outbox[0].body

        self.assertIn("Haplochromis sp. 'kenya gold'", rendered)
        self.assertNotIn('&#x27;', rendered)
        self.assertNotIn('&quot;', rendered)
        # Markup from free-text approver_notes must still be neutralized.
        self.assertNotIn('<script>', rendered)
        self.assertIn('&lt;script&gt;', rendered)
        self.assertIn('&amp; good luck', rendered)

    def test_status_change_email_ccs_club_liaison_when_club_has_one(self):
        club = AquaristClub.objects.create(
            name='Liaison Club', acronym='LC',
            cares_liaison_name='Liam Liaison', cares_liason_email='liaison@example.com',
        )
        self.registration.affiliate_club = club
        self.registration.save(update_fields=['affiliate_club'])

        sent = send_status_change_email(self.registration, 'Status Update', 'Your registration was approved.')
        self.assertTrue(sent)
        self.assertEqual(mail.outbox[0].cc, ['liaison@example.com'])

    def test_status_change_email_no_cc_when_club_has_no_liaison_email(self):
        club = AquaristClub.objects.create(name='No Liaison Club', acronym='NLC')
        self.registration.affiliate_club = club
        self.registration.save(update_fields=['affiliate_club'])

        sent = send_status_change_email(self.registration, 'Status Update', 'Your registration was approved.')
        self.assertTrue(sent)
        self.assertEqual(mail.outbox[0].cc, [])

    def test_status_change_email_no_cc_when_no_club_selected(self):
        sent = send_status_change_email(self.registration, 'Status Update', 'Your registration was approved.')
        self.assertTrue(sent)
        self.assertEqual(mail.outbox[0].cc, [])

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        EMAIL_BCC_ADDRESSES=['bcc@example.com'],
        CELERY_TASK_ALWAYS_EAGER=True,
    )
    def test_bcc_applied(self):
        mail.outbox = []
        sent = send_status_change_email(
            self.registration,
            'Status Update',
            'Your registration status has changed.',
        )
        self.assertTrue(sent)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('bcc@example.com', mail.outbox[-1].bcc)

    def test_transition_helper_matches_required_statuses(self):
        self.assertTrue(
            _is_status_change_notification_transition(
                CaresRegistration.CaresRegistrationStatus.OPEN,
                CaresRegistration.CaresRegistrationStatus.APPROVED,
            )
        )
        self.assertTrue(
            _is_status_change_notification_transition(
                CaresRegistration.CaresRegistrationStatus.RESUBMIT,
                CaresRegistration.CaresRegistrationStatus.DECLINED,
            )
        )
        self.assertFalse(
            _is_status_change_notification_transition(
                CaresRegistration.CaresRegistrationStatus.OPEN,
                CaresRegistration.CaresRegistrationStatus.OPEN,
            )
        )

    def test_notify_view_get_and_send(self):
        self.client.force_login(self.staff_user)
        self.registration.status = CaresRegistration.CaresRegistrationStatus.APPROVED
        self.registration.approver_notes = 'Nice work.'
        self.registration.save()

        response = self.client.get(reverse('caresRegistrationNotifyAquarist', args=[self.registration.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'species/cares/caresRegistrationNotifyAquarist.html')
        self.assertContains(response, 'Notify Registrant by Email')
        self.assertContains(response, f'Hello {self.registration.aquarist_name}!')
        self.assertContains(response, 'has been approved!')
        self.assertContains(response, 'Approver notes:')
        self.assertContains(response, 'Nice work.')
        self.assertContains(response, 'Your CARES Team')

        response = self.client.post(
            reverse('caresRegistrationNotifyAquarist', args=[self.registration.id]),
            {
                'action': 'send',
                'subject': 'Subject from approver',
                'body': 'Custom body text',
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('caresRegistration', args=[self.registration.id]), response.url)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, 'Subject from approver')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True)
class RegistrationLookupSummaryEmailTests(TestCase):
    """
    The anonymous "check your CARES registration status" lookup must not
    render registration details to whoever typed the email in - it should
    email the summary to that address instead, and show the same
    confirmation message regardless of whether a match was found.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_root = tempfile.mkdtemp(prefix='speciesnet-test-media-')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.override_media = override_settings(MEDIA_ROOT=self._media_root, DEFAULT_FROM_EMAIL='caresspecies@gmail.com')
        self.override_media.enable()

        self.user = User.objects.create_user(email='creator@example.com', username='creator', password='x')
        self.species = Species.objects.create(
            name='Julidochromis marksmithi', category='CIC', cares_family='CIC', created_by=self.user,
        )
        self.registration = CaresRegistration.objects.create(
            name='reg', aquarist_name='Alice', aquarist_email='alice@example.com',
            species=self.species, species_source='src',
            verification_photo=SimpleUploadedFile('v.jpg', b'fake', content_type='image/jpeg'),
        )
        mail.outbox = []

    def tearDown(self):
        self.override_media.disable()

    def test_send_registration_summary_email_sends_to_matched_address(self):
        send_registration_summary_email('alice@example.com', [self.registration])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['alice@example.com'])
        self.assertEqual(mail.outbox[0].subject, 'Your CARES Registrations Summary')
        self.assertIn('Julidochromis marksmithi', mail.outbox[0].body)

    LOOKUP_MESSAGE = 'If CARES registrations are linked to this address, an email will be sent.'

    def test_lookup_with_matching_email_sends_email_and_hides_details(self):
        # the lookup now sends the self-service request email (registrations plus, when approved, an update link)
        response = self.client.post(reverse('registrationLookup'), {'email': 'alice@example.com'})
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'species/cares/registrationLookup.html')
        self.assertContains(response, self.LOOKUP_MESSAGE)
        self.assertNotContains(response, 'Julidochromis marksmithi')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['alice@example.com'])
        self.assertEqual(mail.outbox[0].subject, 'Your CARES registrations')
        self.assertIn('Julidochromis marksmithi', mail.outbox[0].body)

    def test_lookup_with_unmatched_email_sends_no_email_but_same_message(self):
        response = self.client.post(reverse('registrationLookup'), {'email': 'nobody@example.com'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.LOOKUP_MESSAGE)
        self.assertEqual(len(mail.outbox), 0)
