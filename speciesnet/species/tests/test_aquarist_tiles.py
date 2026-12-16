"""
The Aquarists page "Recent Updates" and the Fishroom share one species instance tile
(species/speciesInstanceTile.html); Recent Updates adds who updated it.
"""
from django.test import TestCase
from django.urls import reverse

from species.models import Species, SpeciesInstance, User


class AquaristTileTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(username='keeper', email='keeper@example.com', password='pw')
        self.species = Species.objects.create(name='Xenotoca doadrioi', category='LIV', global_region='NAM', render_cares=True)
        self.instance = SpeciesInstance.objects.create(
            name='Xenotoca doadrioi', user=self.user, species=self.species, currently_keep=True,
            collection_point='Ojo Caliente', have_spawned=True, young_available=True)

    def test_recent_updates_use_fishroom_tile(self):
        response = self.client.get(reverse('aquarists'))
        self.assertContains(response, 'species-card species-tile')
        self.assertContains(response, 'Ojo Caliente')
        self.assertContains(response, 'badge badge-breeding')
        self.assertContains(response, 'badge badge-young-available')
        self.assertContains(response, 'badge badge-cares')
        self.assertContains(response, reverse('speciesInstance', args=[self.instance.id]))
        self.assertContains(response, f'ago by\n            <a href="{reverse("aquarist", args=[self.user.id])}"', html=False)

    def test_fishroom_tile_has_no_updated_by_line(self):
        response = self.client.get(reverse('aquarist', args=[self.user.id]) + '?view=tile')
        self.assertContains(response, 'species-card species-tile')
        self.assertContains(response, 'badge badge-breeding')
        self.assertNotContains(response, 'ago by')
