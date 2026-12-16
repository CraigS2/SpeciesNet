"""
BAP (Breeder Award Program) related views:
- Submissions (create, edit, delete, list)
- Leaderboards
- Genus and Species points configuration
- Import/Export BAP data
"""

## TODO Review ALL  if request.method == 'POST': statements and confirm/add else to handle validation feedback to user if bad data entered

from .base import *
from species.services.bap_service import (
    approve_bap_submission,
    create_bap_submission,
    bap_leaderboard_for_year,
    resolve_bap_points,
)
from species.services.bap_totals import refresh_aquarist_totals
from species.services.notes_service import notes_requirements_met

### BAP Submission Views

@login_required(login_url='login')
def bapSubmission(request, pk):
    bap_submission = BapSubmission.objects.get(id=pk)
    cur_user = request.user
    userCanEdit = user_can_edit_club(request.user, bap_submission.club)
    
    if not userCanEdit:
        userCanEdit = bap_submission.aquarist == request.user
    
    if not (user_is_club_member(cur_user, bap_submission.club) or userCanEdit):
        raise PermissionDenied
    
    logger.info('User %s viewed bapSubmission: %s (%s)', 
               request.user.username, bap_submission.name, str(bap_submission.id))
    note_check = notes_requirements_met(bap_submission.speciesInstance, bap_submission.club)
    context = {
        'bap_submission': bap_submission,
        'userCanEdit': userCanEdit,
        'missing_required_notes': note_check.get('missing_fields', []),
    }
    return render(request, 'species/bapSubmission.html', context)


@login_required(login_url='login')
def createBapSubmission(request, pk):
    club = AquaristClub.objects.get(id=pk)
    
    if not (user_is_club_member(request.user, club) or request.user.is_staff):
        raise PermissionDenied
    
    speciesInstance = SpeciesInstance.objects.get(id=request.session['species_instance_id'])
    logger.info("request.session['species_instance_id'] retrieved for bapSubmission: %s", 
               str(request.session['species_instance_id']))

    pts = resolve_bap_points(speciesInstance, club)

    for warning in pts['warnings']:
        if 'not yet configured' in warning:
            messages.info(request, warning)
        else:
            messages.error(request, warning)

    form = None
    if pts['points'] > 0:
        name = f"{speciesInstance.user.username} - {club.name} - {speciesInstance.name}"
        form = BapSubmissionForm(initial={
            'name': name,
            'aquarist': speciesInstance.user,
            'club': club,
            'speciesInstance': speciesInstance
        }, species_instance=speciesInstance)
        
        if request.method == 'POST': 
            form = BapSubmissionForm(request.POST, species_instance=speciesInstance)
            if form.is_valid():
                # Save spawning/fry-rearing notes onto the linked SpeciesInstance
                speciesInstance.spawning_notes = form.cleaned_data.get('spawning_notes', '')
                speciesInstance.fry_rearing_notes = form.cleaned_data.get('fry_rearing_notes', '')
                speciesInstance.save()

                bap_submission = create_bap_submission(
                    speciesInstance, club,
                    committed_by=request.user,
                )
                note_check = notes_requirements_met(speciesInstance, club)
                if note_check['nudge_fields']:
                    messages.info(request, f'Optional notes not provided: {", ".join(note_check["nudge_fields"])}')

                send_asn_notification_email(
                    subject=f'ASN: New BAP Submission - {bap_submission.speciesInstance.species.name}',
                    body=(
                        f'New BapSubmission created.\n\n'
                        f'Club:     {bap_submission.club.name}\n'
                        f'Species:  {bap_submission.speciesInstance.species.name}\n'
                        f'Aquarist: {bap_submission.aquarist.username}\n'
                        f'Points:   {bap_submission.points}\n'
                    )
                )

                logger.info('User %s created bapSubmission for club:  %s (%s)',
                          request.user.username, club.name, str(club.id))
                return HttpResponseRedirect(reverse("bapSubmission", args=[bap_submission.id]))
    
    context = {'form': form, 'club': club, 'speciesInstance': speciesInstance}
    return render(request, 'species/createBapSubmission.html', context)


@login_required(login_url='login')
def editBapSubmission(request, pk):
    bap_submission = BapSubmission.objects.get(id=pk)
    old_status = bap_submission.status      # the bound form changes the instance in place
    name = bap_submission.name
    aquarist = bap_submission.aquarist
    bapClub = bap_submission.club
    speciesInstance = bap_submission.speciesInstance

    userIsBapAdmin = user_can_edit_club(request.user, bap_submission.club)
    if not (userIsBapAdmin or request.user.is_staff):
        if not bap_submission.aquarist == request.user:
            raise PermissionDenied()

    print('bap_submission edit - points before edit: ' + str(bap_submission.points))
    form = None
    if userIsBapAdmin:
        form = BapSubmissionFormAdminEdit(instance=bap_submission)
    else:
        form = BapSubmissionFormEdit(instance=bap_submission)
    
    if request.method == 'POST':
        if userIsBapAdmin:
            form = BapSubmissionFormAdminEdit(request.POST, instance=bap_submission)
        else:
            form = BapSubmissionFormEdit(request.POST, instance=bap_submission)
        
        print('editBapSubmission post value points:  ' + str(request.POST.get('points')))

        if form.is_valid():
            pending = form.save(commit=False)
            pending.name = name
            pending.aquarist = aquarist
            pending.club = bapClub
            pending.speciesInstance = speciesInstance
            pending.species = speciesInstance.species if speciesInstance else pending.species
            new_status = form.cleaned_data.get('status')

            # Save spawning/fry-rearing notes onto the linked SpeciesInstance
            if speciesInstance:
                speciesInstance.spawning_notes = form.cleaned_data.get('spawning_notes', '')
                speciesInstance.fry_rearing_notes = form.cleaned_data.get('fry_rearing_notes', '')
                speciesInstance.save()

            try:
                approved = BapSubmission.BapSubmissionStatus.APPROVED
                if userIsBapAdmin and new_status == approved and old_status != approved:
                    # approve_bap_submission runs the duplicate and notes checks and sets the status itself
                    pending.status = old_status
                    pending.save()
                    pending = approve_bap_submission(pending, request.user)
                else:
                    pending.save()
                    if approved in (old_status, pending.status):
                        refresh_aquarist_totals(pending.aquarist_id, pending.club_id)
            except ValueError as exc:
                messages.error(request, str(exc))
                context = {'form': form, 'bap_submission': bap_submission, 'userIsBapAdmin': userIsBapAdmin}
                return render(request, 'species/editBapSubmission.html', context)
            bap_submission = pending
            print('editBapSubmission cleaned_data points: ' + str(form.cleaned_data.get('points')))
            print('bap_submission edit - points after edit: ' + str(bap_submission.points))
            logger.info('User %s edited bapSubmission:  %s (%s)',
                       request.user.username, bap_submission.name, str(bap_submission.id))
            return HttpResponseRedirect(reverse("bapSubmission", args=[bap_submission.id]))
    
    note_check = notes_requirements_met(bap_submission.speciesInstance, bap_submission.club)
    context = {
        'form': form,
        'bap_submission': bap_submission,
        'userIsBapAdmin': userIsBapAdmin,
        'missing_required_notes': note_check.get('missing_fields', []),
    }
    return render(request, 'species/editBapSubmission.html', context)


@login_required(login_url='login')
def deleteBapSubmission(request, pk):
    bap_submission = BapSubmission.objects.get(id=pk)
    club = bap_submission.club
    userIsBapAdmin = user_can_edit_club(request.user, bap_submission.club)
    
    if not (userIsBapAdmin or request.user.is_staff):
        if not bap_submission.aquarist == request.user:
            raise PermissionDenied()
    
    if request.method == 'POST':
        logger.info('User %s deleted bapSubmission: %s (%s)',
                   request.user.username, bap_submission.name, str(bap_submission.id))
        was_approved = bap_submission.status == BapSubmission.BapSubmissionStatus.APPROVED
        aquarist_id = bap_submission.aquarist_id
        bap_submission.delete()
        if was_approved:
            refresh_aquarist_totals(aquarist_id, club.id)
        return redirect('/bapSubmissions/' + str(club.id))
    
    object_type = 'BAP Submission'
    object_name = bap_submission.speciesInstance.name + ' BAP Submission'
    context = {'object_type': object_type, 'object_name': object_name}
    return render(request, 'species/deleteConfirmation.html', context)


### BAP Submissions List View

class BapSubmissionsView(LoginRequiredMixin, ListView):
    model = BapSubmission
    template_name = "species/bapSubmissions.html"
    context_object_name = "bap_submissions"
    paginate_by = 200

    def get_bap_club(self):
        if not hasattr(self, '_bap_club'):
            bap_club_id = self.kwargs.get('pk')
            self._bap_club = AquaristClub.objects.get(id=bap_club_id)
        return self._bap_club

    def get(self, request, *args, **kwargs):
        # If no status filter was specified (fresh link into the page) default to status OPEN
        if 'status' not in request.GET:
            querystring = request.GET.copy()
            querystring['status'] = BapSubmission.BapSubmissionStatus.OPEN
            return redirect(f'{request.path}?{querystring.urlencode()}')
        return super().get(request, *args, **kwargs)
    
    def get_queryset(self):
        bap_club = self.get_bap_club()
        if not (user_is_club_member(self.request.user, bap_club) or self.request.user.is_staff):
            raise PermissionDenied
        
        queryset = BapSubmission.objects.filter(club=bap_club).order_by('-created')
        status = self.request.GET.get('status', '')
        if status:
            queryset = queryset.filter(status=status)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['bap_club'] = self.get_bap_club()
        context['status'] = BapSubmission.BapSubmissionStatus.choices
        context['selected_status'] = self.request.GET.get('status', '')
        
        # Manage Participant list and associated Filtering
        aquarist_ids = set(self.get_queryset().values_list('aquarist', flat=True))
        bap_participants = User.objects.filter(id__in=aquarist_ids)
        print('aquarist_ids=' + str(aquarist_ids))
        context['bap_participants'] = bap_participants
        
        selected_bap_participant_id = self.request.GET.get('bap_participants', 'all')
        context['selected_bap_participant_id'] = selected_bap_participant_id
        context['userCanEdit'] = user_can_edit_club(self.request.user, self.get_bap_club()) or self.request.user.is_staff
        context['bap_tier_by_user'] = {
            lt.aquarist_id: lt.current_tier
            for lt in BapLifetimeTotal.objects.filter(club=self.get_bap_club()).select_related('current_tier')
        }
        
        logger.info('User %s viewed bapSubmissions', self.request.user.username)
        
        if selected_bap_participant_id != 'all' and selected_bap_participant_id.isdigit():
            aquarist_id = int(selected_bap_participant_id)
            context['bap_submissions'] = self.get_queryset().filter(aquarist=aquarist_id)
        else:
            context['bap_submissions'] = self.get_queryset()

        for sub in context['bap_submissions']:
            tier = context['bap_tier_by_user'].get(sub.aquarist_id)
            sub.current_tier_display = f'{tier.icon} {tier.name}'.strip() if tier else ''
        
        return context

@login_required(login_url='login')
def exportBapSubmissions(request):
    # all clubs' submissions, linked from tools2 - staff only
    if not user_can_edit(request.user):
        raise PermissionDenied()
    logger.info('Staff user %s exported BAP submissions to CSV.', request.user.username)
    return export_csv_bap_submissions()
    
### BAP Leaderboard

class BapLeaderboardView(LoginRequiredMixin, ListView):
    model = BapLeaderboard
    template_name = "species/bapLeaderboard.html"
    context_object_name = "bap_leaderboard"
    paginate_by = 50

    def get_bap_club(self):
        if not hasattr(self, '_bap_club'):
            bap_club_id = self.kwargs.get('pk')
            self._bap_club = AquaristClub.objects.get(id=bap_club_id)
        return self._bap_club

    def get_queryset(self):
        bap_club = self.get_bap_club()
        if not (user_is_club_member(self.request.user, bap_club) or self.request.user.is_staff):
            raise PermissionDenied
        
        current_year = BapYear.objects.get_open(bap_club)
        return bap_leaderboard_for_year(bap_club, current_year)

    def get_context_data(self, **kwargs):
        logger.info('User %s viewed bapLeaderboard', self.request.user.username)
        context = super().get_context_data(**kwargs)
        context['bap_club'] = self.get_bap_club()
        context['bap_lifetime_totals'] = BapLifetimeTotal.objects.filter(club=self.get_bap_club()).select_related('aquarist', 'current_tier').order_by('-points', '-species_count')
        context['current_bap_year'] = BapYear.objects.get_open(self.get_bap_club())
        context['show_tiers'] = BapTier.objects.filter(club=self.get_bap_club(), program=BapTier.Program.BAP).exists()
        record_page_view(PageViewCount.PageType.BAP_LEADERBOARD, self.get_bap_club().id, self.request.user.is_authenticated)
        return context


### BAP Genus Points Configuration

class BapGenusView(LoginRequiredMixin, ListView):
    model = BapGenus
    template_name = "species/bapGenus.html"
    context_object_name = "bap_genus_list"
    paginate_by = 100

    def get_bap_club(self):
        if not hasattr(self, '_bap_club'):
            self._bap_club = AquaristClub.objects.get(id=self.kwargs.get('pk'))
        return self._bap_club
    
    def post(self, request, pk):
        # update club BapGenus list with new genus names since last config
        club = get_object_or_404(AquaristClub, pk=pk)
        current_bap_genus_set = BapGenus.objects.filter(club=club)
        current_genus_names = set()
        for bapGenus in current_bap_genus_set:
            current_genus_names.add (bapGenus.name)
        print ('BapGenusSet update - current genus count: ' + str(len(current_genus_names)))
        species_set = Species.objects.all()
        new_genus_names = set()
        for species in species_set:
            genus_name = species.genus_name 
            if genus_name not in current_genus_names: 
                if genus_name not in new_genus_names: 
                    print('BapGenus initialization of new genus name:  ' + genus_name)
                    new_genus_names.add(genus_name)
                    bapGP = BapGenus(name=genus_name, club=club, example_species=species, points=club.bap_default_points)
                    bapGP.save()
                    
                    try:
                        print('updateBapGenusSet - getting number of species for ' + genus_name)
                        genus_species = Species.objects.filter(name__regex=r'^' + genus_name + r'\s')
                        bapGP.species_count = len(genus_species)
                        bapGP.save()
                        print(f'BapGenus object {bapGP.name} species count set:  {bapGP.species_count}')
                    except ObjectDoesNotExist:
                        print(f'updateBapGenusSet - ObjectDoesNotExist exception for {genus_name}')
                        error_msg = f"Initialization error:  BapGenus object not found:  {genus_name}"
                        messages.error(self.request, error_msg)
                        logger.error('Initializing bapGenus list: entry not found for genus: %s', genus_name)
                    except MultipleObjectsReturned:
                        print(f'updateBapGenusSet - MultipleObjectsReturned exception for {genus_name}')
                        error_msg = f"Initialization error: Multiple BapGenus objects found for Genus: {genus_name}"
                        messages.error(self.request, error_msg)
                        logger.error('Initializing bapGenus list: multiple entries found for genus: %s', genus_name)

        if len(new_genus_names) > 0:
            print(f'BapGenus set updated - new genus entry count: {len(new_genus_names)}')
            logger.info('Update of bapGenus list complete for %s:  New genus count: %s', club.name, len(new_genus_names))
            pop_name = new_genus_names.pop()
            genus_update_msg = 'Successfully updated BAP Genus Config - added: ' + pop_name
            for name in new_genus_names:
                genus_update_msg = genus_update_msg + ', ' + name
            messages.success(request, genus_update_msg)
        else:
            print(f'BapGenus set update - no new genus entries found')
            logger.info('BAPGenus update requested - no new Genus names found. Club:  %s: ', club.name)
            messages.success(request, 'No new genus names found.')

        # Redirect back to the same page
        next_url = request.POST.get('next', request.path)
        return redirect(next_url)

    def initialize_bap_genus_list(self):
        club = self.get_bap_club()
        species_set = Species.objects.all()
        genus_names = set()  # Prevents duplicate entries
        
        for species in species_set:
            species_name = species.name.lstrip()  # Clean out leading spaces
            if species_name and ' ' in species_name:
                genus_name = species_name.split(' ')[0]
                if genus_name not in genus_names: 
                    print('BapGenus initialization genus name:  ' + genus_name)
                    genus_names.add(genus_name)
                    bapGP = BapGenus(name=genus_name, club=club, example_species=species, points=club.bap_default_points)
                    bapGP.save()
                    
                    try:
                        print('initialize_bap_genus_list - getting number of species for ' + genus_name)
                        genus_species = Species.objects.filter(name__regex=r'^' + genus_name + r'\s')
                        bapGP.species_count = len(genus_species)
                        bapGP.save()
                        print(f'BapGenus object {bapGP.name} species count set:  {bapGP.species_count}')
                    except ObjectDoesNotExist:
                        print(f'initialize_bap_genus_list - ObjectDoesNotExist exception for {genus_name}')
                        error_msg = f"Initialization error:  BapGenus object not found:  {genus_name}"
                        messages.error(self.request, error_msg)
                        logger.error('Initializing bapGenus list: entry not found for genus: %s', genus_name)
                    except MultipleObjectsReturned:
                        print(f'initialize_bap_genus_list - MultipleObjectsReturned exception for {genus_name}')
                        error_msg = f"Initialization error: Multiple BapGenus objects found for Genus: {genus_name}"
                        messages.error(self.request, error_msg)
                        logger.error('Initializing bapGenus list: multiple entries found for genus: %s', genus_name)

        print(f'BapGenus initialized - genus count: {len(genus_names)}')
        logger.info('Initialization of bapGenus list complete for %s:  Genus count: %s', club.name, len(genus_names))

    def get_queryset(self):
        club = self.get_bap_club()
        if not (user_is_club_member(self.request.user, club) or self.request.user.is_staff):
            raise PermissionDenied
        
        category = self.request.GET.get('category', '')
        if not BapGenus.objects.filter(club=club).exists():
            self.initialize_bap_genus_list()
            print('Initializing BapGenus for club: ' + club.name)
        
        if category:
            queryset = BapGenus.objects.filter(club=club, example_species__category=category)
        else:
            queryset = BapGenus.objects.filter(club=club)
        
        return queryset.select_related('example_species')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['categories'] = Species.Category.choices
        context['selected_category'] = self.request.GET.get('category', '')
        context['bap_club'] = self.get_bap_club()
        context['userCanEdit'] = user_can_edit_club(self.request.user, self.get_bap_club())
        logger.info('User %s viewed bapGenusView', self.request.user.username)
        return context


@login_required(login_url='login')
def editBapGenus(request, pk):
    bapGP = BapGenus.objects.get(id=pk)
    club = bapGP.club
    userCanEdit = user_can_edit_club(request.user, club)
    
    if not userCanEdit:
        raise PermissionDenied()
    
    form = BapGenusForm(instance=bapGP)
    if request.method == 'POST':
        form = BapGenusForm(request.POST, instance=bapGP)
        if form.is_valid():
            bapGP = form.save()
            logger.info('User %s edited bapGenus: %s (%s)',
                       request.user.username, bapGP.name, str(bapGP.id))
            return HttpResponseRedirect(reverse("bapGenus", args=[club.id]))
    
    context = {'form': form, 'bapGP': bapGP, 'club': club}
    return render(request, 'species/editBapGenus.html', context)


@login_required(login_url='login')
def deleteBapGenus(request, pk):
    bapGP = BapGenus.objects.get(id=pk)
    club = bapGP.club
    userCanEdit = user_can_edit_club(request.user, club)
    
    if not userCanEdit:
        raise PermissionDenied()
    
    if request.method == 'POST': 
        logger.info('User %s deleted bapGenus: %s (%s)',
                   request.user.username, bapGP.name, str(bapGP.id))
        bapGP.delete()
        return HttpResponseRedirect(reverse("bapGenus", args=[club.id]))
    
    object_type = 'BapGenus'
    object_name = 'BAP Genus Points'
    context = {'object_type': object_type, 'object_name': object_name}
    return render(request, 'species/deleteConfirmation.html', context)


### BAP Species Points Configuration

class BapSpeciesView(LoginRequiredMixin, ListView):
    model = BapSpecies
    template_name = "species/bapSpecies.html"
    context_object_name = "bap_species_list"
    paginate_by = 100

    def get_bap_club(self):
        if not hasattr(self, '_bap_club'):
            self._bap_club = AquaristClub.objects.get(id=self.kwargs.get('pk'))
        return self._bap_club

    def get_queryset(self):
        club = self.get_bap_club()
        if not (user_is_club_member(self.request.user, club) or self.request.user.is_staff):
            raise PermissionDenied
        
        category = self.request.GET.get('category', '')
        if category:
            queryset = BapSpecies.objects.filter(club=club, species__category=category)
        else:
            queryset = BapSpecies.objects.filter(club=club)
        
        return queryset.select_related('species')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['categories'] = Species.Category.choices
        context['selected_category'] = self.request.GET.get('category', '')
        context['bap_club'] = self.get_bap_club()
        context['userCanEdit'] = user_can_edit_club(self.request.user, self.get_bap_club()) or self.request.user.is_staff
        self.request.session['BSRT'] = 'BSV'  # Return page for BapSpecies create/edit/del
        logger.info('User %s viewed bapSpeciesView', self.request.user.username)
        return context


class BapGenusSpeciesView(LoginRequiredMixin, ListView):
    model = BapSpecies
    template_name = "species/bapGenusSpecies.html"
    context_object_name = "genus_bap_species_list"

    def get_bgp(self):
        if not hasattr(self, '_bgp'):
            self._bgp = BapGenus.objects.select_related('club', 'example_species').get(id=self.kwargs.get('pk'))
        return self._bgp

    def get_bap_club(self):
        bgp = self.get_bgp()
        return bgp.club

    def get_genus_name(self):
        bgp = self.get_bgp()
        return bgp.example_species.genus_name

    def get_species_without_bsp_overrides(self):
        bgp = self.get_bgp()
        # Store bgp for use in createBapSpecies and editBapSpecies
        self.request.session['BSRT'] = 'BGSV'  # Return page for BapSpecies edit/del
        self.request.session['bap_genus_id'] = bgp.id
        logger.info("request.session['bap_genus_id'] set for create/edit/delete BapSpecies by BapGenusSpeciesView:  %s", str(bgp.id))
        
        club = self.get_bap_club()
        genus_name = self.get_genus_name()

        try:
            bapGP = BapGenus.objects.get(name=genus_name, club=club)
        except ObjectDoesNotExist:
            error_msg = f"BapGenus entry not found!  Genus: {genus_name}"
            messages.error(self.request, error_msg)
            logger.error('BapGenus entry not found for genus: %s', genus_name)
        except MultipleObjectsReturned:
            error_msg = f"Multiple BapGenus entries found for Genus: {genus_name}"
            messages.error(self.request, error_msg)
            logger.error('Multiple BapGenus entries found for genus:  %s', genus_name)

        species_set = Species.objects.filter(name__regex=r'^' + genus_name + r'\s')
        bsp_set = BapSpecies.objects.filter(club=club, name__regex=r'^' + genus_name + r'\s')
        bsp_species_ids = list(bsp_set.values_list('species_id', flat=True))
        results_set = species_set.exclude(id__in=bsp_species_ids)
        
        species_count = species_set.count()
        print(f'Comparing species count ({species_count}) to bgp count ({bgp.species_count})')
        if species_count != bgp.species_count:
            bgp.species_count = species_count
            bgp.save()
            print(f'bgp {bgp.name} updated species count:  {bgp.species_count}')
        
        return results_set

    def get_queryset(self):
        bgp = self.get_bgp()
        club = self.get_bap_club()
        
        if not (user_is_club_member(self.request.user, club) or self.request.user.is_staff):
            raise PermissionDenied
        
        genus_name = self.get_genus_name()
        queryset = BapSpecies.objects.filter(club=club, name__regex=r'^' + genus_name + r'\s').select_related('species')
        override_count = queryset.count()
        print(f'BapGenusSpeciesView query BapSpecies override count: {override_count}')
        
        if bgp.species_override_count != override_count:
            bgp.species_override_count = override_count
            bgp.save()  # Cache species_override_count for optimization
            print(f'BapGenus object {bgp.name} species_override_count updated: {bgp.species_override_count}')
        
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['bgp'] = self.get_bgp()
        context['bap_club'] = self.get_bap_club()
        context['userCanEdit'] = user_can_edit_club(self.request.user, self.get_bap_club())
        context['available_species'] = self.get_species_without_bsp_overrides()
        logger.info('User %s viewed bapGenusSpeciesView', self.request.user.username)
        return context


@login_required(login_url='login')
def createBapSpecies(request, pk):
    bapGP = BapGenus.objects.get(id=request.session['bap_genus_id'])
    bSPRT = request.session['BSRT']  # BapSpecies Return Target
    bgp_id = request.session['bap_genus_id']
    logger.info("request.session['bap_genus_id'] retrieved for createBapSpecies: %s", str(request.session['bap_genus_id']))
    
    species = Species.objects.get(id=pk)
    club = bapGP.club
    userCanEdit = user_can_edit_club(request.user, club)
    
    if not userCanEdit:
        raise PermissionDenied()
    
    form = BapSpeciesForm(initial={'points': bapGP.points})
    if request.method == 'POST':
        form = BapSpeciesForm(request.POST)
        if form.is_valid():
            bapSP = form.save(commit=False)
            bapSP.name = species.name
            bapSP.species = species
            bapSP.club = club
            bapSP.save()
            logger.info('User %s created bapSpecies for species: %s (%s)',
                       request.user.username, species.name, str(species.id))
            if bSPRT and bSPRT == 'BGSV':
                return HttpResponseRedirect(reverse("bapGenusSpecies", args=[bgp_id]))
            return HttpResponseRedirect(reverse("bapSpecies", args=[club.id]))
    
    context = {'form': form, 'club': club, 'species': species, 'bapSP': False}
    return render(request, 'species/editBapSpecies.html', context)


@login_required(login_url='login')
def editBapSpecies(request, pk):
    bapSP = BapSpecies.objects.get(id=pk)
    species = bapSP.species
    club = bapSP.club
    bSPRT = request.session['BSRT']
    bgp_id = request.session['bap_genus_id']
    logger.info("request.session['bap_genus_id'] retrieved by editBapSpecies: %s", str(request.session['bap_genus_id']))
    
    userCanEdit = user_can_edit_club(request.user, club)
    if not userCanEdit:
        raise PermissionDenied()
    
    form = BapSpeciesForm(instance=bapSP)
    if request.method == 'POST':
        form = BapSpeciesForm(request.POST, instance=bapSP)
        if form.is_valid():
            bapSP = form.save()
            logger.info('User %s edited bapSpecies: %s (%s)',
                       request.user.username, bapSP.name, str(bapSP.id))
            if bSPRT and bSPRT == 'BGSV':
                return HttpResponseRedirect(reverse("bapGenusSpecies", args=[bgp_id]))
            return HttpResponseRedirect(reverse("bapSpecies", args=[club.id]))
    
    context = {'form':  form, 'club': club, 'species': species, 'bapSP': bapSP}
    return render(request, 'species/editBapSpecies.html', context)


@login_required(login_url='login')
def deleteBapSpecies(request, pk):
    bapSP = BapSpecies.objects.get(id=pk)
    club = bapSP.club
    bSPRT = request.session['BSRT']
    bgp_id = request.session['bap_genus_id']
    logger.info("request.session['bap_genus_id'] retrieved by deleteBapSpecies:  %s", str(request.session['bap_genus_id']))
    
    userCanEdit = user_can_edit_club(request.user, club)
    if not userCanEdit:
        raise PermissionDenied()
    
    if request.method == 'POST':
        logger.info('User %s deleted bapSpecies: %s (%s)',
                   request.user.username, bapSP.name, str(bapSP.id))
        bapSP.delete()
        if bSPRT and bSPRT == 'BGSV':
            return HttpResponseRedirect(reverse("bapGenusSpecies", args=[bgp_id]))
        return HttpResponseRedirect(reverse("bapSpecies", args=[club.id]))
    
    object_type = 'BapSpecies'
    object_name = 'BAP Species Points'
    context = {'object_type':  object_type, 'object_name': object_name}
    return render(request, 'species/deleteConfirmation.html', context)


### Import/Export BAP Data

@login_required(login_url='login')
def importClubBapGenus(request, pk):
    if not request.user.is_admin:
        raise PermissionDenied()
    
    bap_club = AquaristClub.objects.get(id=pk)
    current_user = request.user
    form = ImportCsvForm()
    
    if request.method == 'POST':
        form = ImportCsvForm(request.POST, request.FILES)
        if form.is_valid():
            import_archive = form.save()
            import_csv_bap_genus(import_archive, current_user, bap_club)
            return HttpResponseRedirect(reverse("importArchiveResults", args=[import_archive.id]))
    
    return render(request, "species/import/importClubBapGenus.html", {"form": form})


@login_required(login_url='login')
def exportClubBapGenus(request, pk):
    if not user_can_edit(request.user):     # exports are staff only
        raise PermissionDenied()
    club = get_object_or_404(AquaristClub, pk=pk)
    return export_csv_bap_genus(club)



### BAP Overview Page

def bap_submissions_overview(request):
    if request.user.is_authenticated:
        logger.info('User %s visited bap_submissions_overview page. ', request.user.username)
    else:
        logger.info('Anonymous user visited bap_submissions_overview page.')
    return render(request, 'species/bap_submissions_overview.html')