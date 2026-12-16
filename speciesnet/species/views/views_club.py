"""
AquaristClub-related views: club management, membership, admin functions
Handles club profiles, member management, and club administration
"""
## TODO Review ALL  if request.method == 'POST': statements and confirm/add else to handle validation feedback to user if bad data entered

from .base import *
from django.db import transaction
from django.http import Http404
from urllib.parse import quote

### View All Clubs

@login_required(login_url='login')
def aquaristClubs(request):
    aquaristClubs = AquaristClub.objects.all()
    userCanEdit = user_can_edit(request.user)
    context = {'aquaristClubs':  aquaristClubs, 'userCanEdit': userCanEdit}
    logger.info('User %s visited aquaristClubs', request.user.username)
    return render(request, 'species/aquaristClubs.html', context)


### View Single Club

@login_required(login_url='login')
def aquaristClub(request, pk):
    club = get_object_or_404(AquaristClub, id=pk)
    aquaristClubMembers = None
    cur_user = request.user
    userIsAdmin = cur_user.is_admin
    userCanEdit = user_can_edit_club(cur_user, club)
    userIsMember = user_is_club_member(cur_user, club)
    userIsPending = user_is_pending_club_member(cur_user, club)
    enableClubFeatures = True
    site_id = getattr(settings, 'SITE_ID', 1)
    if site_id == 2:
        enableClubFeatures = False
        
    logger.info('User %s visited club:  %s (%s)', request.user.username, club.name, str(club.id))
    context = {
        'aquaristClub': club,
        'aquaristClubMembers': aquaristClubMembers,
        'enableClubFeatures': enableClubFeatures,
        'userIsAdmin': userIsAdmin,
        'userCanEdit': userCanEdit,
        'userIsMember': userIsMember,
        'userIsPending': userIsPending
    }
    record_page_view(PageViewCount.PageType.AQUARIST_CLUB, club.id, request.user.is_authenticated)
    return render(request, 'species/aquaristClub.html', context)


### Create Club

@login_required(login_url='login')
def createAquaristClub(request):
    # While in beta restrict creation of clubs to staff level admin only
    if not request.user.is_staff:
        raise PermissionDenied()
    
    site_id = getattr(settings, 'SITE_ID', 1)
    is_site2 = (site_id == 2)

    if request.method == 'POST': 
        if is_site2:
            form = AquaristClubForm2BB(request.POST, request.FILES)
        else:
            form = AquaristClubForm2(request.POST, request.FILES)

        print ('Processing create Aquarist Club form')
        if form.is_valid():
            print ('Processing create Aquarist Club form - validated input')
            aquaristClub = form.save(commit=False)  # creates instance, no DB write
            if is_site2:
                aquaristClub.require_member_approval = False
                aquaristClub.bap_default_points = 10
                aquaristClub.cares_muliplier = 1
                aquaristClub.is_bap_club = False
                aquaristClub.is_cares_club = True
            aquaristClub.save()
            if aquaristClub.logo_image:
                processUploadedImageFile(aquaristClub.logo_image, aquaristClub.name, request)
            logger.info('User %s created club: %s (%s)', request.user.username, aquaristClub.name, str(aquaristClub.id))
            return HttpResponseRedirect(reverse("aquaristClub", args=[aquaristClub.id]))
        
        else:
            print('Form errors:', form.errors)
    
    #form = AquaristClubForm()
    print ('Initializing create Aquarist Club form')
    if is_site2:
        form = AquaristClubForm2BB()   # Bare Bones Club no BAP etc.
    else:
        form = AquaristClubForm2() 

    context = {'form':  form}
    return render(request, 'species/createAquaristClub.html', context)


### Edit Club

@login_required(login_url='login')
def editAquaristClub(request, pk):
    aquaristClub = AquaristClub.objects.get(id=pk)
    userCanEdit = user_can_edit_club(request.user, aquaristClub)
    site_id = getattr(settings, 'SITE_ID', 1)

    if not userCanEdit: 
        raise PermissionDenied()
    
    if request.method == 'POST':
        if site_id == 2:
            form = AquaristClubForm2BB(request.POST, request.FILES, instance=aquaristClub)
        else:
            form = AquaristClubForm2(request.POST, request.FILES, instance=aquaristClub)

        if form.is_valid():
            print ('AquaristClub edit form is_valid')
            aquaristClub = form.save()
            if aquaristClub.logo_image:
                processUploadedImageFile(aquaristClub.logo_image, aquaristClub.name, request)
            logger.info('User %s edited club: %s (%s)', request.user.username, aquaristClub.name, str(aquaristClub.id))
            return HttpResponseRedirect(reverse("aquaristClub", args=[aquaristClub.id]))
        else:
            print ('AquaristClub edit form NOT is_valid')
            messages.error(request, 'Please correct the errors highlighted below.')
    else:
        if site_id == 2:
            form = AquaristClubForm2BB(instance=aquaristClub)   # Bare Bones Club no BAP etc.
        else:
            form = AquaristClubForm2(instance=aquaristClub)

    # the club-admin API is Site 1 only
    context = {'form':  form, 'aquaristClub': aquaristClub, 'show_club_api_key': site_id == 1}
    return render(request, 'species/editAquaristClub.html', context)


### Delete Club

@login_required(login_url='login')
def deleteAquaristClub(request, pk):
    aquaristClub = AquaristClub.objects.get(id=pk)
    userCanEdit = user_can_edit_club(request.user, aquaristClub)
    
    if not userCanEdit:
        raise PermissionDenied()
    
    if request.method == 'POST':
        logger.info('User %s deleted club: %s', request.user.username, aquaristClub.name)
        aquaristClub.delete()
        return redirect('aquaristClubs')
    
    object_type = 'Aquarist Club'
    object_name = aquaristClub.name
    context = {'object_type': object_type, 'object_name': object_name}
    return render(request, 'species/deleteConfirmation.html', context)


### Club Admin

@login_required(login_url='login')
def aquaristClubAdmin(request, pk):
    cur_user = request.user
    club = AquaristClub.objects.get(id=pk)
    clubMembers = AquaristClubMember.objects.filter(club=club).select_related('user')
    userCanEdit = user_can_edit_club(cur_user, club)
    
    if not userCanEdit:
        raise PermissionDenied()
    
    logger.info('User %s aquaristClubAdmin for club: %s (%s)', request.user.username, club.name, str(club.id))
    context = {'club':  club, 'clubMembers':  clubMembers}
    return render(request, 'species/aquaristClubAdmin.html', context)


### Club Members List

class AquaristClubMemberListView(LoginRequiredMixin, ListView):
    model = AquaristClubMember
    template_name = "species/aquaristClubMembers.html"
    context_object_name = "member_list"
    paginate_by = 100

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.club = get_object_or_404(AquaristClub, pk=self.kwargs['pk'])
        print("AquaristClubMemberListView setup called")

    def get_club(self):
        return self.club

    def get_queryset(self):
        queryset = AquaristClubMember.objects.filter(club=self.club).select_related('user')
        print("AquaristClubMemberListView get_queryset called")
        return queryset

    def get_userCanEdit(self):
        club = self.get_club()
        user = self.request.user
        if not (user_is_club_member(user, club) or user.is_staff):
            raise PermissionDenied
        return user_can_edit_club(user, club)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['club'] = self.get_club()
        context['userCanEdit'] = self.get_userCanEdit()
        logger.info('User %s viewed AquaristClubMemberListView for club: %s', 
                   self.request.user.username, self.get_club().name)
        return context


### View Single Club Member

@login_required(login_url='login')
def aquaristClubMember(request, pk):
    aquaristClubMember = AquaristClubMember.objects.get(id=pk)
    userCanEdit = user_can_edit_club(request.user, aquaristClubMember.club)
    
    if not (user_is_club_member(request.user, aquaristClubMember.club) or userCanEdit):
        raise PermissionDenied
    
    logger.info('User %s viewed Club Member: %s (%s)', 
               request.user.username, aquaristClubMember.name, str(aquaristClubMember.id))
    context = {'aquaristClubMember': aquaristClubMember, 'userCanEdit': userCanEdit}
    return render(request, 'species/aquaristClubMember.html', context)


### Create Club Member (Join Club)

def _redirect_existing_member(request, club):
    """Already a member, or a request is pending: back to the club page instead of a second row."""
    existing = AquaristClubMember.objects.filter(user=request.user, club=club)
    if not existing.exists():
        return None
    if existing.filter(membership_approved=True).exists():
        messages.info(request, f'You are already a member of {club.name}.')
    else:
        messages.info(request, f'Your request to join {club.name} is pending approval.')
    return HttpResponseRedirect(reverse("aquaristClub", args=[club.id]))


@login_required(login_url='login')
def createAquaristClubMember(request, pk):
    club = get_object_or_404(AquaristClub, id=pk)
    user = request.user
    redirect_response = _redirect_existing_member(request, club)
    if redirect_response:
        return redirect_response
    form = AquaristClubMemberJoinForm()
    
    if request.method == 'POST':
        form = AquaristClubMemberJoinForm(request.POST)
        form.instance.name = club.acronym + ': ' + user.username
        form.instance.user = request.user
        form.instance.club = club
        
        if form.is_valid():
            with transaction.atomic():
                # Lock the user's row so a double-clicked submit waits here, then sees the first join
                User.objects.select_for_update().filter(pk=user.pk).first()
                redirect_response = _redirect_existing_member(request, club)
                if redirect_response:
                    return redirect_response
                member = form.save(commit=False)
                if not member.club.require_member_approval:
                    print("Auto-accepting Club Membership")
                    member.membership_approved = True
                else:
                    print("New Club Membership request - needs admin approval")
                member.bap_participant = True
                member.save()
            logger.info('User %s joined club:  %s (%s)', request.user.username, club.name, str(club.id))
            return HttpResponseRedirect(reverse("aquaristClub", args=[club.id]))
    
    context = {'form':  form, 'aquaristClub': club}
    return render(request, 'species/createAquaristClubMember.html', context)


### Edit Club Member

@login_required(login_url='login')
def editAquaristClubMember(request, pk):
    aquaristClubMember = AquaristClubMember.objects.get(id=pk)
    club = aquaristClubMember.club
    userCanEdit = user_can_edit_club(request.user, aquaristClubMember.club)
    
    if not userCanEdit:
        raise PermissionDenied()
    
    form = AquaristClubMemberForm(instance=aquaristClubMember)
    if request.method == 'POST':
        form2 = AquaristClubMemberForm(request.POST, instance=aquaristClubMember)
        if form2.is_valid:
            form2.save()
            logger.info('User %s edited club member: %s (%s)', 
                       request.user.username, aquaristClubMember.name, str(aquaristClubMember.id))
        return HttpResponseRedirect(reverse("aquaristClubMembers", args=[club.id]))
    
    context = {'form': form, 'aquaristClubMember': aquaristClubMember}
    return render(request, 'species/editAquaristClubMember.html', context)


### Delete Club Member

@login_required(login_url='login')
def deleteAquaristClubMember(request, pk):
    aquaristClubMember = AquaristClubMember.objects.get(id=pk)
    aquaristClub = aquaristClubMember.club
    userCanEdit = user_can_edit_club(request.user, aquaristClubMember.club)
    
    if not userCanEdit:
        raise PermissionDenied()
    
    if request.method == 'POST':
        logger.info('User %s deleted club member: %s (%s)', 
                   request.user.username, aquaristClubMember.name, str(aquaristClubMember.id))
        aquaristClubMember.delete()
        return HttpResponseRedirect(reverse("aquaristClub", args=[aquaristClub.id]))
    
    context = {'aquaristClubMember': aquaristClubMember, 'aquaristClub':  aquaristClub}
    return render(request, 'species/deleteAquaristClubMember.html', context)


### Club Species (All Club Species, Club CARES Species)

class ClubSpeciesListView(LoginRequiredMixin, ListView):
    """Species kept by approved club members. Members show as usernames, or first-last names with ?names=full."""
    model = SpeciesInstance
    template_name = "species/clubSpecies.html"
    context_object_name = "member_species_list"
    paginate_by = 100
    cares_only = False
    page_title = 'All Club Species'

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.club = get_object_or_404(AquaristClub, pk=self.kwargs['pk'])

    def get_club(self):
        return self.club

    def show_full_names(self):
        return self.request.GET.get('names') == 'full'

    def get_base_queryset(self):
        queryset = SpeciesInstance.objects.filter(
            currently_keep=True,
            user__user_club_members__club=self.get_club(),
            user__user_club_members__membership_approved=True 
        )
        if self.cares_only:
            queryset = queryset.filter(species__render_cares=True)
        return queryset.select_related('user', 'species').distinct()

    def get_queryset(self):
        queryset = self.get_base_queryset()
        
        # Apply filters from GET parameters
        selected_member = self.request.GET.get('member')
        selected_species = self.request.GET.get('species_kept')
        
        if selected_member:
            queryset = queryset.filter(user_id=selected_member)
        
        if selected_species:
            queryset = queryset.filter(species_id=selected_species)
        
        return queryset.order_by('name', 'user__username', 'id')    # aquarist species name, as shown

    def get_userCanEdit(self):
        club = self.get_club()
        user = self.request.user
        if not (user_is_club_member(user, club) or user.is_staff):
            raise PermissionDenied
        return user_can_edit_club(user, club)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['club'] = self.get_club()
        context['userCanEdit'] = self.get_userCanEdit()
        context['userCanAddSpecies'] = user_can_publish_species(self.request.user) or user_can_draft_species(self.request.user)
        context['cares_only'] = self.cares_only
        context['page_title'] = self.page_title
        context['show_full_names'] = self.show_full_names()
        
        # Get base queryset (without pagination and without current filters applied)
        base_queryset = self.get_base_queryset()
        
        club_members = base_queryset.values_list(
            'user__id', 'user__username', 'user__first_name', 'user__last_name'
        ).order_by().distinct()     # clear the model's default ordering, or DISTINCT keeps one row per species
        if self.show_full_names():
            context['club_members'] = sorted(
                ((user_id, f"{first_name} {last_name}".strip() or User(username=username).get_display_name())
                 for user_id, username, first_name, last_name in club_members),
                key=lambda member: member[1].lower())
        else:
            context['club_members'] = sorted(
                ((user_id, User(username=username).get_display_name()) for user_id, username, first_name, last_name in club_members),
                key=lambda member: member[1].lower())
        
        species_list = base_queryset.values_list(
            'species__id', 'species__name'
        ).distinct().order_by('species__name')
        context['species_kept_list'] = list(species_list)
        
        context['selected_member'] = self.request.GET.get('member', '')
        context['selected_species_kept'] = self.request.GET.get('species_kept', '')

        # filters and name display carried on the pagination links
        query = {key: value for key, value in (('member', context['selected_member']),
                                                ('species_kept', context['selected_species_kept']),
                                                ('names', 'full' if self.show_full_names() else '')) if value}
        context['page_query'] = ''.join(f'&{key}={quote(str(value))}' for key, value in query.items())

        if self.cares_only:
            self.add_registration_status(context)
        
        logger.info('User %s viewed %s for club: %s', 
                   self.request.user.username, self.page_title, self.get_club().name)
        return context

    def add_registration_status(self, context):
        # slick tweaking of the existing context appends objects in memory 'enriching' them for rendering related data
        # latest registration per (species, keeper email) for the whole page in one query
        page_species_instances = list(context.get(self.context_object_name) or context.get('object_list') or [])
        page_emails = {(si.user.email or '').lower() for si in page_species_instances}
        latest_registrations = {}
        for registration in CaresRegistration.objects.filter(
            species_id__in={si.species_id for si in page_species_instances}
        ).order_by('lastUpdated'):
            key = (registration.species_id, (registration.aquarist_email or '').lower())
            if key[1] in page_emails:
                latest_registrations[key] = registration    # ascending order, so the newest wins
        for species_instance in page_species_instances:
            registration = latest_registrations.get((species_instance.species_id, (species_instance.user.email or '').lower()))
            species_instance.cares_registration_status = (
                registration.get_status_display() if registration else None
            )


class ClubCaresSpeciesListView(ClubSpeciesListView):
    cares_only = True
    page_title = 'Club CARES Species'


# @login_required(login_url='login')
# def importAquaristClubs(request):
#     userCanEdit = user_is_admin (request.user)
#     if not userCanEdit:
#         raise PermissionDenied()
    
#     if request.method == 'POST':
#         form = ImportCsvForm(request.POST, request.FILES)
#         if form.is_valid():
#             import_archive = form.save()
#             import_csv_aquarist_clubs(import_archive, current_user)
#             return HttpResponseRedirect(reverse("importArchiveResults", args=[import_archive.id]))
        
#     form = ImportCsvForm()
#     return render(request, "species/importAquaristClubs.html", {"form": form})

@login_required(login_url='login')
def exportAquaristClubs(request):
    if not user_can_edit(request.user):     # exports are staff only
        raise PermissionDenied()
    return export_csv_aquaristClubs()

@login_required(login_url='login')
def exportAquaristClubMembers(request):
    if not user_can_edit(request.user):     # exports are staff only
        raise PermissionDenied()
    return export_csv_aquaristClubMembers()

### Import Proxy Members

@login_required(login_url='login')
def importProxyMembers(request, pk):
    """
    Club admin view to bulk-create proxy member accounts from a list of email addresses.

    GET  — render the import form.
    POST — validate emails, run import_proxy_users, render per-row results.

    Only club admins (is_club_admin or is_cares_admin) or staff may access this view.
    """
    from species.forms import ProxyMemberImportForm
    from species.services.proxy_user_service import (
        import_proxy_users,
        OUTCOME_CREATED, OUTCOME_EXISTING_ACCOUNT, OUTCOME_ALREADY_INVITED, OUTCOME_ERROR,
    )

    club = get_object_or_404(AquaristClub, pk=pk)
    userCanEdit = user_can_edit_club(request.user, club)
    if not userCanEdit:
        raise PermissionDenied()

    if request.method == 'POST':
        form = ProxyMemberImportForm(request.POST)
        if form.is_valid():
            email_list = form.cleaned_data['email_list']
            results = import_proxy_users(email_list, club, invited_by=request.user)

            created_count = sum(1 for r in results if r['outcome'] == OUTCOME_CREATED)
            skipped_existing = sum(1 for r in results if r['outcome'] == OUTCOME_EXISTING_ACCOUNT)
            skipped_invited = sum(1 for r in results if r['outcome'] == OUTCOME_ALREADY_INVITED)
            error_count = sum(1 for r in results if r['outcome'] == OUTCOME_ERROR)

            logger.info(
                'User %s ran proxy member import for club %s: created=%s existing=%s already_invited=%s errors=%s',
                request.user.username, club.name, created_count, skipped_existing, skipped_invited, error_count,
            )
            context = {
                'club': club,
                'results': results,
                'created_count': created_count,
                'skipped_existing': skipped_existing,
                'skipped_invited': skipped_invited,
                'error_count': error_count,
                'OUTCOME_CREATED': OUTCOME_CREATED,
                'OUTCOME_EXISTING_ACCOUNT': OUTCOME_EXISTING_ACCOUNT,
                'OUTCOME_ALREADY_INVITED': OUTCOME_ALREADY_INVITED,
                'OUTCOME_ERROR': OUTCOME_ERROR,
            }
            return render(request, 'species/importProxyMembersResults.html', context)
        # form invalid: fall through to re-render with errors
    else:
        form = ProxyMemberImportForm()

    context = {'form': form, 'club': club}
    return render(request, 'species/importProxyMembers.html', context)


### Club API Key management


@login_required(login_url='login')
@require_POST
def generateClubApiKey(request, pk):
    """Generate (or regenerate) the club API key for a club.

    The raw key is shown exactly once in the response; it is never re-displayed.
    Gated by the same ``user_can_edit_club`` permission used for all club-admin
    actions.
    """
    if getattr(settings, 'SITE_ID', 1) != 1:
        raise Http404()     # the club-admin API is Site 1 only
    club = get_object_or_404(AquaristClub, pk=pk)
    if not user_can_edit_club(request.user, club):
        return HttpResponseForbidden('You do not have permission to manage this club.')
    raw_key = club.generate_club_api_key()
    context = {
        'club': club,
        'raw_key': raw_key,
        'userCanEdit': True,
    }
    return render(request, 'species/clubApiKeyGenerated.html', context)


@login_required(login_url='login')
@require_POST
def revokeClubApiKey(request, pk):
    """Revoke (clear) the club API key for a club.

    Gated by the same ``user_can_edit_club`` permission used for all club-admin
    actions.
    """
    if getattr(settings, 'SITE_ID', 1) != 1:
        raise Http404()     # the club-admin API is Site 1 only
    club = get_object_or_404(AquaristClub, pk=pk)
    if not user_can_edit_club(request.user, club):
        return HttpResponseForbidden('You do not have permission to manage this club.')
    club.revoke_club_api_key()
    return redirect('editAquaristClub', pk=club.pk)


def clubApiDocs(request):
    """
    Reference documentation for the club-admin API (the endpoints
    authenticated via a club's X-Club-Api-Key). No club-specific data is
    shown — it's a static reference, safe to view without being signed in.
    """
    return render(request, 'species/clubApiDocs.html')
