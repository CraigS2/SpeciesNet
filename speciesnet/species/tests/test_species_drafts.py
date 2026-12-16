"""
Tests for Species Edit Drafts (Site 2) - "Species Edit Drafts — Requirements.md":
Species Admins save edits and new species as drafts for their CARES families;
staff and is_admin publish directly and approve or reject drafts.
"""
import io
import shutil
import tempfile

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from species.asn_tools.asn_utils import species_admin_families, user_can_edit_s
from species.models import CaresApprover, ImportArchive, Species, SpeciesCollectionLocation, SpeciesImportStaging, User
from species.services import species_draft_service as drafts

Family = Species.CaresFamily
Review = SpeciesImportStaging.ReviewStatus


def _photo(name='fish.jpg', color='blue'):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (40, 30), color).save(buf, format='JPEG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/jpeg')


def _user(username, families=(), **flags):
    user = User.objects.create_user(username=username, email=f'{username}@example.com', password='pw', **flags)
    for family in families:
        CaresApprover.objects.create(name=username, approver=user, specialty=family)
    return user


@override_settings(SITE_ID=2, SITE2_URL='http://cares.test', EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True, DEFAULT_FROM_EMAIL='site@example.com')
class SpeciesDraftTestCase(TestCase):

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
        self.sa = _user('sa', [Family.LIVEBEARERS, Family.RAINBOWFISH], is_species_admin=True)
        self.sa2 = _user('sa2', [Family.LIVEBEARERS], is_species_admin=True)
        self.sa_none = _user('sanone', is_species_admin=True)
        self.staff = _user('staff', is_staff=True)
        self.reviewer = _user('reviewer', is_admin=True)
        self.staff_sa = _user('staffsa', [Family.LIVEBEARERS], is_staff=True, is_species_admin=True)
        self.plain = _user('plain')
        self.species = Species.objects.create(
            name='Xenotoca doadrioi', category='LIV', global_region='NAM', cares_family=Family.LIVEBEARERS,
            cares_classification='CEN', description='A goodeid.', local_distribution='Mexico', render_cares=True)
        self.other = Species.objects.create(
            name='Aulonocara jacobfreibergi', category='CIC', global_region='AFR', cares_family=Family.EA_CICHLIDS,
            cares_classification='CVU', render_cares=True)
        mail.outbox = []

    def tearDown(self):
        self.override_media.disable()

    def form_data(self, species=None, **changes):
        species = species or self.species
        data = {
            'name': species.name, 'alt_name': species.alt_name, 'common_name': species.common_name,
            'description': species.description, 'photo_credit': species.photo_credit,
            'global_region': species.global_region, 'local_distribution': species.local_distribution,
            'cares_family': species.cares_family, 'cares_classification': species.cares_classification,
            'cares_assessment_date': '', 'iucn_red_list': species.iucn_red_list, 'iucn_assessment_date': '',
        }
        data.update(changes)
        return data

    def edit(self, user, species=None, **changes):
        species = species or self.species
        self.client.force_login(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('editCaresSpecies', args=[species.pk]), self.form_data(species, **changes))

    def draft(self):
        return drafts.draft_rows().get()


class PermissionTests(SpeciesDraftTestCase):

    def test_families_from_every_approver_record_and_udf_is_undefined_only(self):
        udf = _user('udf', [Family.UNDEFINED], is_species_admin=True)
        self.assertEqual(species_admin_families(self.sa), {Family.LIVEBEARERS, Family.RAINBOWFISH})
        self.assertEqual(species_admin_families(udf), {Family.UNDEFINED})
        self.client.force_login(udf)
        self.assertEqual(self.client.get(reverse('editCaresSpecies', args=[self.species.pk])).status_code, 403)

    def test_species_admin_without_approver_record_is_forbidden(self):
        self.client.force_login(self.sa_none)
        self.assertEqual(self.client.get(reverse('editCaresSpecies', args=[self.species.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('createCaresSpecies')).status_code, 403)

    def test_outside_family_forbidden_and_edit_button_hidden(self):
        self.client.force_login(self.sa)
        self.assertEqual(self.client.get(reverse('editCaresSpecies', args=[self.other.pk])).status_code, 403)
        self.assertNotContains(self.client.get(reverse('caresSpecies', args=[self.other.pk])), 'Edit Species')
        self.assertContains(self.client.get(reverse('caresSpecies', args=[self.species.pk])), 'Edit Species')

    def test_create_forbidden_for_plain_user(self):
        self.client.force_login(self.plain)
        self.assertEqual(self.client.get(reverse('createCaresSpecies')).status_code, 403)

    def test_delete_and_hidden_field_edit_are_publish_level(self):
        self.client.force_login(self.sa)
        self.assertEqual(self.client.get(reverse('deleteCaresSpecies', args=[self.species.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('editCaresSpecies2', args=[self.species.pk])).status_code, 403)
        self.assertNotContains(self.client.get(reverse('editCaresSpecies', args=[self.species.pk])), 'Delete Species')
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(reverse('deleteCaresSpecies', args=[self.species.pk])).status_code, 200)

    def test_collection_locations_kept_for_own_families(self):
        self.client.force_login(self.sa)
        self.assertEqual(self.client.get(reverse('speciesCollectionLocations', args=[self.species.pk])).status_code, 200)
        self.client.post(reverse('createSpeciesCollectionLocation', args=[self.species.pk]), {'name': 'Rio Tamazula'})
        self.assertTrue(SpeciesCollectionLocation.objects.filter(species=self.species, name='Rio Tamazula').exists())
        self.assertEqual(self.client.get(reverse('speciesCollectionLocations', args=[self.other.pk])).status_code, 403)

    @override_settings(SITE_ID=1)
    def test_site_1_unchanged(self):
        self.assertTrue(user_can_edit_s(self.sa_none, self.species))         # is_species_admin edits directly
        Species.objects.filter(pk=self.species.pk).update(created_by=self.plain)
        self.species.refresh_from_db()
        self.assertTrue(user_can_edit_s(self.plain, self.species))           # same-day creator rule

    def test_site_2_has_no_same_day_creator_rule(self):
        Species.objects.filter(pk=self.species.pk).update(created_by=self.plain)
        self.species.refresh_from_db()
        self.assertFalse(user_can_edit_s(self.plain, self.species))


class DraftEditTests(SpeciesDraftTestCase):

    def test_save_creates_draft_and_leaves_species_unchanged(self):
        response = self.edit(self.sa, common_name='Rainbow Goodeid', cares_classification='CCR')
        self.assertRedirects(response, reverse('caresSpecies', args=[self.species.pk]), fetch_redirect_response=False)
        self.species.refresh_from_db()
        self.assertEqual(self.species.common_name, '')
        self.assertEqual(ImportArchive.objects.filter(name=drafts.DRAFT_ARCHIVE_NAME).count(), 1)
        draft = self.draft()
        self.assertEqual(draft.action, SpeciesImportStaging.ImportAction.UPDATE)
        self.assertEqual(draft.new_common_name, 'Rainbow Goodeid')
        self.assertEqual(set(drafts.field_changes(draft)), {'common_name', 'cares_classification'})

    def test_reopen_reloads_draft_and_resave_updates_same_row(self):
        self.edit(self.sa, common_name='Rainbow Goodeid')
        response = self.client.get(reverse('editCaresSpecies', args=[self.species.pk]))
        self.assertContains(response, 'An existing species edit draft was found and has been reloaded.')
        self.assertContains(response, 'value="Rainbow Goodeid"')
        self.assertContains(response, 'Save Draft for Review')
        self.edit(self.sa, common_name='Goodeid')
        self.assertEqual(drafts.draft_rows().count(), 1)
        self.assertEqual(self.draft().new_common_name, 'Goodeid')

    def test_second_species_admin_shares_the_draft(self):
        self.edit(self.sa, common_name='Rainbow Goodeid')
        self.edit(self.sa2, alt_name='Xenotoca sp.', common_name='Rainbow Goodeid')
        draft = self.draft()
        self.assertEqual([entry['username'] for entry in drafts.saved_by(draft)], ['sa', 'sa2'])
        self.assertEqual(draft.new_alt_name, 'Xenotoca sp.')

    def test_refused_saves(self):
        response = self.edit(self.sa, cares_family=Family.EA_CICHLIDS)
        self.assertContains(response, 'Choose one of the CARES families you approve for.')
        response = self.edit(self.sa, name='Aulonocara jacobfreibergi')
        self.assertContains(response, 'already exists')
        response = self.edit(self.sa)
        self.assertContains(response, 'Nothing differs from the current species')
        self.assertFalse(drafts.draft_rows().exists())

    def test_photo_stored_not_applied_and_deleted_on_reject(self):
        self.client.force_login(self.sa)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('editCaresSpecies', args=[self.species.pk]),
                             {**self.form_data(), 'species_image': _photo()})
        draft = self.draft()
        path = draft.changed_fields['_photo']
        self.assertTrue(path)
        from django.core.files.storage import default_storage
        self.assertTrue(default_storage.exists(path))
        self.species.refresh_from_db()
        self.assertFalse(self.species.species_image)
        drafts.reject_draft(draft, self.reviewer, 'Not a side view')
        self.assertFalse(default_storage.exists(path))

    def test_staff_and_admin_edit_directly(self):
        for user, name in ((self.staff, 'Staff edit'), (self.reviewer, 'Admin edit'), (self.staff_sa, 'Staff SA edit')):
            self.edit(user, common_name=name)
            self.species.refresh_from_db()
            self.assertEqual(self.species.common_name, name)
        self.assertFalse(drafts.draft_rows().exists())


class NewSpeciesDraftTests(SpeciesDraftTestCase):

    def create(self, user, **changes):
        self.client.force_login(user)
        data = self.form_data(**{'name': 'Xenotoca lyonsi', 'description': 'New goodeid.', **changes})
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('createCaresSpecies'), data)

    def test_new_species_saved_as_draft(self):
        response = self.create(self.sa)
        self.assertRedirects(response, reverse('caresSpeciesSearch'), fetch_redirect_response=False)
        self.assertFalse(Species.objects.filter(name='Xenotoca lyonsi').exists())
        draft = self.draft()
        self.assertEqual(draft.action, SpeciesImportStaging.ImportAction.NEW)
        self.assertEqual(draft.new_name, 'Xenotoca lyonsi')

    def test_new_species_refusals(self):
        response = self.create(self.sa, name='Xenotoca doadrioi')
        self.assertRedirects(response, reverse('caresSpecies', args=[self.species.pk]), fetch_redirect_response=False)
        self.assertContains(self.create(self.sa, cares_family=Family.EA_CICHLIDS), 'Choose one of the CARES families')
        self.assertContains(self.create(self.sa, cares_classification='NOTC'), 'must declare Risk Classification')
        self.create(self.sa)
        self.assertContains(self.create(self.sa2), 'already waiting for review')
        self.assertEqual(drafts.draft_rows().count(), 1)

    def test_staff_create_directly(self):
        self.create(self.reviewer)
        self.assertTrue(Species.objects.filter(name='Xenotoca lyonsi').exists())
        self.assertFalse(drafts.draft_rows().exists())

    def test_approve_creates_species_with_author_and_blocks_duplicates(self):
        self.create(self.sa)
        draft = self.draft()
        self.client.force_login(self.reviewer)
        url = reverse('speciesDraft', args=[draft.pk])
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {**self.form_data(name='Xenotoca lyonsi', description='New goodeid.'), 'decision': 'approve'})
        species = Species.objects.get(name='Xenotoca lyonsi')
        self.assertEqual(species.created_by, self.sa)
        self.assertTrue(species.render_cares)

        self.create(self.sa, name='Xenotoca eiseni')
        second = drafts.draft_rows().get(review_status=Review.PENDING)
        Species.objects.create(name='Xenotoca eiseni', category='LIV', global_region='NAM')
        self.client.force_login(self.reviewer)
        response = self.client.post(reverse('speciesDraft', args=[second.pk]),
                                    {**self.form_data(name='Xenotoca eiseni'), 'decision': 'approve'})
        self.assertContains(response, 'already exists')
        second.refresh_from_db()
        self.assertEqual(second.review_status, Review.PENDING)


class ReviewTests(SpeciesDraftTestCase):

    def setUp(self):
        super().setUp()
        self.edit(self.sa, common_name='Rainbow Goodeid', description='A goodeid from Jalisco.')
        self.draft_row = self.draft()
        self.url = reverse('speciesDraft', args=[self.draft_row.pk])
        self.client.force_login(self.reviewer)
        mail.outbox = []

    def test_queue_and_detail_are_reviewer_only(self):
        self.assertContains(self.client.get(reverse('speciesDrafts')), 'Xenotoca doadrioi')
        detail = self.client.get(self.url)
        self.assertContains(detail, 'Approve and Publish')
        self.assertContains(detail, '<ins class="text-success">')
        for user in (self.sa, self.plain):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('speciesDrafts')).status_code, 403)
            self.assertEqual(self.client.get(self.url).status_code, 403)

    @override_settings(SITE_ID=1)
    def test_review_pages_404_on_site_1(self):
        self.assertEqual(self.client.get(reverse('speciesDrafts')).status_code, 404)

    def test_approve_applies_reviewer_adjusted_values(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, {
                **self.form_data(common_name='Rainbow Goodeid', description='Adjusted by reviewer.'),
                'decision': 'approve', 'review_notes': 'Thanks',
            })
        self.assertRedirects(response, reverse('caresSpecies', args=[self.species.pk]), fetch_redirect_response=False)
        self.species.refresh_from_db()
        self.assertEqual(self.species.common_name, 'Rainbow Goodeid')
        self.assertEqual(self.species.description, 'Adjusted by reviewer.')
        self.assertEqual(self.species.last_edited_by, self.sa)
        self.draft_row.refresh_from_db()
        self.assertEqual(self.draft_row.review_status, Review.APPROVED)
        self.assertEqual(self.draft_row.reviewed_by, self.reviewer)
        self.assertEqual(self.draft_row.import_archive.import_status, ImportArchive.ImportStatus.FULL)
        self.assertEqual([m.subject for m in mail.outbox], ['Your species draft was published: Xenotoca doadrioi'])
        self.assertIn('Thanks', mail.outbox[0].body)
        # closed drafts are never reloaded
        self.client.force_login(self.sa)
        self.assertNotContains(self.client.get(reverse('editCaresSpecies', args=[self.species.pk])), 'has been reloaded')

    def test_approve_applies_draft_photo(self):
        self.client.force_login(self.sa)
        self.client.post(reverse('editCaresSpecies', args=[self.species.pk]),
                         {**self.form_data(common_name='Rainbow Goodeid'), 'species_image': _photo()})
        path = self.draft().changed_fields['_photo']
        self.client.force_login(self.reviewer)
        self.client.post(self.url, {**self.form_data(common_name='Rainbow Goodeid'), 'decision': 'approve'})
        self.species.refresh_from_db()
        self.assertEqual(self.species.species_image.name, path)

    def test_reject_requires_note_and_leaves_species(self):
        response = self.client.post(self.url, {'decision': 'reject'})
        self.assertContains(response, 'Please add a note')
        self.draft_row.refresh_from_db()
        self.assertEqual(self.draft_row.review_status, Review.PENDING)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, {'decision': 'reject', 'review_notes': 'Please cite a source.'})
        self.draft_row.refresh_from_db()
        self.assertEqual(self.draft_row.review_status, Review.REJECTED)
        self.species.refresh_from_db()
        self.assertEqual(self.species.common_name, '')
        self.assertEqual(mail.outbox[0].subject, 'Your species draft was not approved: Xenotoca doadrioi')
        self.assertIn('Please cite a source.', mail.outbox[0].body)

    def test_decision_emails_everyone_who_saved(self):
        self.edit(self.sa2, common_name='Rainbow Goodeid', alt_name='X. sp.', description='A goodeid from Jalisco.')
        self.client.force_login(self.reviewer)
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, {'decision': 'reject', 'review_notes': 'No'})
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['sa2@example.com', 'sa@example.com'])

    def test_stale_warning_and_direct_change_kept(self):
        Species.objects.filter(pk=self.species.pk).update(local_distribution='Rio Tamazula, Mexico')
        response = self.client.get(self.url)
        self.assertContains(response, 'The species changed after this draft was saved')
        self.assertContains(response, 'Local Distribution')
        self.assertContains(response, 'value="Rio Tamazula, Mexico"')    # form keeps the direct change

    def test_drafts_hidden_from_csv_import_pages(self):
        self.client.force_login(self.staff)
        archive = self.draft_row.import_archive
        self.assertEqual(self.client.get(reverse('reviewSpeciesImport', args=[archive.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('reviewSpeciesImportDetail', args=[self.draft_row.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('commitSpeciesImport', args=[archive.pk])).status_code, 404)


class NotificationTests(SpeciesDraftTestCase):

    def test_every_save_emails_is_admin_users_only(self):
        api = _user('api', is_admin=True, is_staff=True)
        with override_settings(API_SERVICE_EMAIL=api.email):
            self.edit(self.sa, common_name='Rainbow Goodeid')
            self.assertEqual([(m.to, m.subject) for m in mail.outbox],
                             [(['reviewer@example.com'], 'Species draft for review: Xenotoca doadrioi')])
            self.assertIn('Common Name: (empty) to Rainbow Goodeid', mail.outbox[0].body)
            self.assertIn('/tools/species-drafts/', mail.outbox[0].body)
            self.assertEqual(mail.outbox[0].reply_to, ['site@example.com'])
            mail.outbox = []
            self.edit(self.sa, common_name='Goodeid')
            self.assertEqual(mail.outbox[0].subject, 'Species draft updated: Xenotoca doadrioi')
