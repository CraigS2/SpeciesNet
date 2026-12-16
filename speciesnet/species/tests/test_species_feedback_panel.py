"""
Tests for the open Species Feedback panel: shown on species and edit pages to anyone
who can edit the species, who may also archive the feedback once acted on.
"""
from django.test import TestCase, override_settings
from django.urls import reverse

from species.models import CaresApprover, Species, SpeciesFeedback, User
from species.services import species_draft_service as drafts

Family = Species.CaresFamily
PANEL = 'id="speciesFeedbackPanel"'


def _user(username, families=(), **flags):
    user = User.objects.create_user(username=username, email=f'{username}@example.com', password='pw', **flags)
    for family in families:
        CaresApprover.objects.create(name=username, approver=user, specialty=family)
    return user


class FeedbackPanelMixin:

    def setUp(self):
        self.staff = _user('staff', is_staff=True)
        self.plain = _user('plain')
        self.species = Species.objects.create(
            name='Xenotoca doadrioi', category='LIV', global_region='NAM', cares_family=Family.LIVEBEARERS,
            cares_classification='CEN', description='A goodeid.', local_distribution='Mexico', render_cares=True)
        self.feedback = SpeciesFeedback.objects.create(
            species=self.species, email='anon.person@example.org', comment='Line one\nLine two <b>bold</b>')

    def archive(self, user, ajax=True, **data):
        self.client.force_login(user)
        headers = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'} if ajax else {}
        return self.client.post(reverse('archiveSpeciesFeedback', args=[self.feedback.pk]), data, **headers)


@override_settings(SITE_ID=2, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True, DEFAULT_FROM_EMAIL='site@example.com')
class Site2FeedbackPanelTests(FeedbackPanelMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.sa = _user('sa', [Family.LIVEBEARERS], is_species_admin=True)
        self.sa_other = _user('saother', [Family.RAINBOWFISH], is_species_admin=True)
        self.reviewer = _user('reviewer', is_admin=True)

    def page(self, user, name='caresSpecies'):
        if user:
            self.client.force_login(user)
        return self.client.get(reverse(name, args=[self.species.pk]))

    def test_species_page_shows_panel_to_editors_only(self):
        self.assertContains(self.page(self.sa), PANEL)
        self.assertContains(self.page(self.staff), PANEL)
        self.assertNotContains(self.page(self.sa_other), PANEL)
        self.assertNotContains(self.page(self.plain), PANEL)
        self.client.logout()
        self.assertNotContains(self.page(None), PANEL)

    def test_panel_text_is_escaped_and_shows_email(self):
        response = self.page(self.staff)
        self.assertContains(response, 'Open Feedback (<span class="js-feedback-count">1</span>)', html=False)
        self.assertContains(response, 'Line one\nLine two &lt;b&gt;bold&lt;/b&gt;')
        self.assertContains(response, 'anon.person,')
        self.assertContains(response, 'anon.person@example.org')

    def test_logged_in_submitter_shows_account_email(self):
        SpeciesFeedback.objects.create(species=self.species, user=self.plain, comment='From a member.')
        response = self.page(self.staff)
        self.assertContains(response, 'plain@example.com')
        self.assertNotContains(response, reverse('aquarist', args=[self.plain.id]))

    def test_no_panel_once_archived(self):
        self.feedback.approved = True
        self.feedback.save()
        self.assertNotContains(self.page(self.staff), PANEL)

    def test_edit_pages_use_side_panel(self):
        self.assertContains(self.page(self.staff, 'editCaresSpecies'), 'offcanvas offcanvas-end')
        self.assertContains(self.page(self.sa, 'editCaresSpecies'), 'offcanvas offcanvas-end')   # draft mode

    def test_draft_review_page_shows_panel(self):
        drafts.save_draft(self.sa, self.species, dict(drafts.live_values(self.species), description='Changed.'), None, None)
        draft = drafts.open_draft(self.species)
        self.client.force_login(self.reviewer)
        self.assertContains(self.client.get(reverse('speciesDraft', args=[draft.pk])), PANEL)

    def test_species_admin_archives_in_place(self):
        response = self.archive(self.sa)
        self.assertEqual(response.json(), {'archived': self.feedback.pk})
        self.feedback.refresh_from_db()
        self.assertTrue(self.feedback.approved)
        self.assertEqual(self.feedback.reviewed_by, self.sa)

    def test_archive_refused_without_edit_rights(self):
        self.assertEqual(self.archive(self.sa_other).status_code, 403)
        self.assertEqual(self.archive(self.plain).status_code, 403)
        self.feedback.refresh_from_db()
        self.assertFalse(self.feedback.approved)

    def test_archive_form_post_returns_to_next(self):
        edit_url = reverse('editCaresSpecies', args=[self.species.pk])
        self.assertRedirects(self.archive(self.sa, ajax=False, next=edit_url), edit_url, fetch_redirect_response=False)

    def test_archive_ignores_offsite_next(self):
        response = self.archive(self.sa, ajax=False, next='https://evil.example.com/')
        self.assertRedirects(response, reverse('caresSpecies', args=[self.species.pk]), fetch_redirect_response=False)

    def test_staff_without_next_return_to_tools(self):
        response = self.archive(self.staff, ajax=False)
        self.assertRedirects(response, reverse('speciesFeedbackTools') + '?filter=all', fetch_redirect_response=False)


class Site1FeedbackPanelTests(FeedbackPanelMixin, TestCase):

    def test_species_and_edit_pages(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('species', args=[self.species.pk])), 'modal fade')
        self.assertContains(self.client.get(reverse('editSpecies', args=[self.species.pk])), 'offcanvas offcanvas-end')
        self.client.force_login(self.plain)
        self.assertNotContains(self.client.get(reverse('species', args=[self.species.pk])), PANEL)

    def test_fishroom_link_instead_of_email(self):
        SpeciesFeedback.objects.create(species=self.species, user=self.plain, comment='From a member.')
        self.client.force_login(self.staff)
        response = self.client.get(reverse('species', args=[self.species.pk]))
        self.assertContains(response, reverse('aquarist', args=[self.plain.id]))
        self.assertNotContains(response, 'plain@example.com')
        self.assertNotContains(response, 'anon.person@example.org')

    def test_plain_user_cannot_archive(self):
        self.assertEqual(self.archive(self.plain).status_code, 403)
