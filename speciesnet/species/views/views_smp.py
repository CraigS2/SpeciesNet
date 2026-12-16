"""
SMP (CARES Species Maintenance Program) leaderboard and the BAP/SMP award tiers.
SMP shares the BAP submission workflow; see species/services/bap_totals.py.
"""
from .base import *

from species.services.bap_totals import refresh_club_tiers


class SmpLeaderboardView(LoginRequiredMixin, ListView):
    model = SmpLeaderboard
    template_name = 'species/smpLeaderboard.html'
    context_object_name = 'smp_leaderboard'
    paginate_by = 50

    def get_smp_club(self):
        if not hasattr(self, '_smp_club'):
            self._smp_club = AquaristClub.objects.get(id=self.kwargs.get('pk'))
        return self._smp_club

    def get_queryset(self):
        club = self.get_smp_club()
        if not (user_is_club_member(self.request.user, club) or self.request.user.is_staff):
            raise PermissionDenied
        if not club.is_smp_club:
            raise Http404
        current_year = BapYear.objects.get_open(club)
        if current_year is None:
            return SmpLeaderboard.objects.none()
        return SmpLeaderboard.objects.filter(club=club, bap_year=current_year).select_related('aquarist').order_by('-points', '-species_count')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        club = self.get_smp_club()
        context['smp_club'] = club
        context['smp_lifetime_totals'] = SmpLifetimeTotal.objects.filter(club=club).select_related('aquarist', 'current_tier').order_by('-points', '-species_count')
        context['current_bap_year'] = BapYear.objects.get_open(club)
        context['show_tiers'] = BapTier.objects.filter(club=club, program=BapTier.Program.SMP).exists()
        return context


class BapTierView(LoginRequiredMixin, ListView):
    model = BapTier
    template_name = 'species/bapTiers.html'
    context_object_name = 'bap_tiers'

    def get_club(self):
        return AquaristClub.objects.get(id=self.kwargs.get('pk'))

    def get_program(self):
        return self.request.GET.get('program', BapTier.Program.BAP)

    def get_queryset(self):
        club = self.get_club()
        if not (user_is_club_member(self.request.user, club) or self.request.user.is_staff):
            raise PermissionDenied
        return BapTier.objects.filter(club=club, program=self.get_program()).order_by('threshold_points')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['club'] = self.get_club()
        context['program'] = self.get_program()
        context['userCanEdit'] = user_can_edit_club(self.request.user, self.get_club()) or self.request.user.is_staff
        return context


@login_required(login_url='login')
def createBapTier(request, pk):
    club = get_object_or_404(AquaristClub, id=pk)
    if not user_can_edit_club(request.user, club):
        raise PermissionDenied
    form = BapTierForm(initial={'program': request.GET.get('program', BapTier.Program.BAP)})
    if request.method == 'POST':
        form = BapTierForm(request.POST)
        if form.is_valid():
            tier = form.save(commit=False)
            tier.club = club
            tier.save()
            refresh_club_tiers(club.id)
            return HttpResponseRedirect(reverse('bapTiers', args=[club.id]) + f'?program={tier.program}')
    return render(request, 'species/editBapTier.html', {'form': form, 'club': club})


@login_required(login_url='login')
def editBapTier(request, pk):
    tier = get_object_or_404(BapTier, id=pk)
    if not user_can_edit_club(request.user, tier.club):
        raise PermissionDenied
    form = BapTierForm(instance=tier)
    if request.method == 'POST':
        form = BapTierForm(request.POST, instance=tier)
        if form.is_valid():
            tier = form.save()
            refresh_club_tiers(tier.club.id)
            return HttpResponseRedirect(reverse('bapTiers', args=[tier.club.id]) + f'?program={tier.program}')
    return render(request, 'species/editBapTier.html', {'form': form, 'club': tier.club, 'tier': tier})


@login_required(login_url='login')
def deleteBapTier(request, pk):
    tier = get_object_or_404(BapTier, id=pk)
    if not user_can_edit_club(request.user, tier.club):
        raise PermissionDenied
    if request.method == 'POST':
        club_id = tier.club.id
        program = tier.program
        tier.delete()
        refresh_club_tiers(club_id)
        return HttpResponseRedirect(reverse('bapTiers', args=[club_id]) + f'?program={program}')
    return render(request, 'species/deleteConfirmation.html', {'object_type': 'BAP Tier', 'object_name': tier.name})
