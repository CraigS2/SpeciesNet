"""
Tests for the All Club Species and Club CARES Species pages: scope, the username / full-name toggle,
Fishroom links, and the buttons on the club page.
"""
from django.test import TestCase
from django.urls import reverse

from species.models import User, Species, SpeciesInstance, AquaristClub, AquaristClubMember


class ClubSpeciesTestCase(TestCase):

    def setUp(self):
        self.club = AquaristClub.objects.create(name='Club', acronym='CLB', is_cares_club=True)
        self.alice = self.member('alice@example.com', 'Alice', 'Zebra')
        self.bob = self.member('bob', 'Bob', 'Apple')
        self.outsider = User.objects.create_user(username='outsider', email='o@x.com', password='pw')
        self.cares = Species.objects.create(name='Cares fish', category='CIC', cares_family='CIC', render_cares=True)
        self.plain = Species.objects.create(name='Plain fish', category='CIC', cares_family='CIC')
        self.alice_cares = SpeciesInstance.objects.create(name='a1', user=self.alice, species=self.cares, currently_keep=True)
        self.bob_plain = SpeciesInstance.objects.create(name='b1', user=self.bob, species=self.plain, currently_keep=True)
        SpeciesInstance.objects.create(name='b2', user=self.bob, species=self.cares, currently_keep=False)
        SpeciesInstance.objects.create(name='o1', user=self.outsider, species=self.plain, currently_keep=True)
        self.client.force_login(self.alice)

    def member(self, username, first, last):
        user = User.objects.create_user(username=username, email=f'{first}@x.com', password='pw',
                                        first_name=first, last_name=last)
        AquaristClubMember.objects.create(name=username, club=self.club, user=user, membership_approved=True)
        return user

    def listed(self, url_name, **params):
        response = self.client.get(reverse(url_name, args=[self.club.id]), params)
        self.assertEqual(response.status_code, 200)
        return response, {si.id for si in response.context['member_species_list']}


class ClubSpeciesPageTests(ClubSpeciesTestCase):

    def test_all_species_lists_kept_species_of_members_only(self):
        response, ids = self.listed('clubAllSpecies')
        self.assertEqual(ids, {self.alice_cares.id, self.bob_plain.id})
        self.assertContains(response, 'CLB All Club Species')
        self.assertNotContains(response, 'CARES Registered?')

    def test_cares_species_lists_cares_only(self):
        response, ids = self.listed('clubCaresSpecies')
        self.assertEqual(ids, {self.alice_cares.id})
        self.assertContains(response, 'CLB Club CARES Species')
        self.assertContains(response, 'CARES Registered?')

    def test_usernames_by_default_linked_to_fishroom(self):
        response, _ = self.listed('clubAllSpecies')
        self.assertContains(response, f'<a href="{reverse("aquarist", args=[self.alice.id])}">alice</a>', html=True)
        self.assertContains(response, f'<a href="{reverse("aquarist", args=[self.bob.id])}">bob</a>', html=True)
        self.assertNotContains(response, 'Zebra')
        self.assertEqual([label for _, label in response.context['club_members']], ['alice', 'bob'])

    def test_full_names_linked_to_fishroom_and_kept_on_pagination(self):
        response, _ = self.listed('clubAllSpecies', names='full')
        self.assertContains(response, f'<a href="{reverse("aquarist", args=[self.alice.id])}">Alice Zebra</a>', html=True)
        self.assertEqual([label for _, label in response.context['club_members']], ['Alice Zebra', 'Bob Apple'])
        self.assertEqual(response.context['page_query'], '&names=full')

        _, ids = self.listed('clubAllSpecies', names='full', member=self.bob.id)
        self.assertEqual(ids, {self.bob_plain.id})

    def test_listed_by_aquarist_species_name(self):
        variant = Species.objects.create(name='Aaa fish', category='CIC', cares_family='CIC')
        last = SpeciesInstance.objects.create(name='Zzz Aaa fish red form', user=self.alice, species=variant,
                                              currently_keep=True)
        response = self.client.get(reverse('clubAllSpecies', args=[self.club.id]))
        self.assertEqual([si.id for si in response.context['member_species_list']],
                         [self.alice_cares.id, self.bob_plain.id, last.id])
        self.assertContains(response, f'<a href="{reverse("speciesInstance", args=[last.id])}">Zzz Aaa fish red form</a>',
                            html=True)

    def test_member_filter_lists_each_member_once(self):
        SpeciesInstance.objects.create(name='b3', user=self.bob, species=self.cares, currently_keep=True)
        for names in ('', 'full'):
            response = self.client.get(reverse('clubAllSpecies', args=[self.club.id]), {'names': names})
            self.assertEqual([user_id for user_id, _ in response.context['club_members']], [self.alice.id, self.bob.id])

    def test_non_members_are_refused(self):
        self.client.force_login(self.outsider)
        for url_name in ('clubAllSpecies', 'clubCaresSpecies'):
            self.assertEqual(self.client.get(reverse(url_name, args=[self.club.id])).status_code, 403)


class ClubPageButtonTests(ClubSpeciesTestCase):

    def test_member_sees_both_buttons_below_club_members(self):
        content = self.client.get(reverse('aquaristClub', args=[self.club.id])).content.decode()
        members = content.index('Club Members</a>')
        self.assertLess(members, content.index('Club CARES Species</a>'))
        self.assertLess(content.index('Club CARES Species</a>'), content.index('All Club Species</a>'))
        self.assertNotIn('Club Administration', content)
        self.assertNotIn('Liasion', content)

    def test_cares_button_only_for_cares_clubs(self):
        AquaristClub.objects.filter(pk=self.club.pk).update(is_cares_club=False)
        response = self.client.get(reverse('aquaristClub', args=[self.club.id]))
        self.assertNotContains(response, 'Club CARES Species')
        self.assertContains(response, 'All Club Species')
