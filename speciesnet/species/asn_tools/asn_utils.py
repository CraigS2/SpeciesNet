from django.conf import settings
from django.shortcuts import get_object_or_404
from django.core.exceptions import ObjectDoesNotExist, MultipleObjectsReturned, ValidationError
from species.models import User, Species, SpeciesReferenceLink, SpeciesComment, SpeciesInstance
from species.models import SpeciesMaintenanceLog, AquaristClub, AquaristClubMember, CaresRegistration, CaresApprover
from species.models import BapSubmission
from django.db.models import URLField, Q
from datetime import datetime
from django.utils import timezone
from urllib.parse import urlparse
import logging, bleach, re

from species.asn_tools.text_normalize import normalize_species_text

logger = logging.getLogger(__name__)

# export_csv_filename

def export_csv_filename (base_name: str) -> str:
    """
    Archive-friendly CSV export filename: '<YYYYMMDD>_<site>_<base_name>.csv',
    e.g. '20261108_asn_species_export.csv'. Site prefix comes from SITE_ID
    (1 = asn, 2 = cso) so exports from both sites sort and stay distinct in
    one backup folder. Date is today in settings.TIME_ZONE.
    """
    site_prefix = 'cso' if getattr(settings, 'SITE_ID', 1) == 2 else 'asn'
    date_stamp = timezone.localdate().strftime('%Y%m%d')
    return f'{date_stamp}_{site_prefix}_{base_name}.csv'


def export_content_disposition (base_name: str) -> str:
    """Content-Disposition header value for an export_csv_filename download."""
    return f'attachment; filename="{export_csv_filename(base_name)}"'

# user_can_edit | user_is_admin

def user_is_admin (cur_user: User):
    user_is_admin = False
    if cur_user.is_authenticated:
        if cur_user.is_admin:
            user_is_admin = True
    return user_is_admin

def user_can_review_species_import (cur_user: User):
    """
    PASS2_SCOPE.md D7: is_admin or is_staff may use the species import/sync
    review tool - but NOT the API service account. create_api_user sets
    is_staff=True on that account so it can authenticate against the REST
    API; it must not also be able to approve/reject/commit staging rows.
    """
    if not cur_user.is_authenticated:
        return False
    api_service_email = (getattr(settings, 'API_SERVICE_EMAIL', '') or '').strip().lower()
    if api_service_email and cur_user.email.strip().lower() == api_service_email:
        return False
    return bool(cur_user.is_admin or cur_user.is_staff)

def user_can_edit (cur_user: User):
    userCanEdit = False
    if cur_user.is_authenticated:
        if cur_user.is_staff:
            userCanEdit = True
    return userCanEdit

def user_can_edit_a (cur_user: User, aquarist: User):
    userCanEdit = False
    if cur_user.is_authenticated:
        if cur_user.is_staff:
            userCanEdit = True      
        elif aquarist == cur_user:
            userCanEdit = True
    return userCanEdit

def user_can_edit_s (cur_user: User, species: Species):
    # Direct save to Species. Site 2: staff and is_admin only - Species Admins
    # save drafts for review instead (Species Edit Drafts P-4, user_can_draft_species).
    created_date = species.created.date()
    today_date = datetime.today().date()
    userCanEdit = False
    if cur_user.is_authenticated:
        if cur_user.is_staff or cur_user.is_admin:
            userCanEdit = True
        elif getattr(settings, 'SITE_ID', 1) == 2:
            userCanEdit = False
        elif cur_user.is_species_admin:
            userCanEdit = True
        elif created_date == today_date:
            if species.created_by == cur_user:
                userCanEdit = True                   # Allow non-admin creator to edit species on same day of creation
    return userCanEdit

def species_admin_families (cur_user: User):
    """
    CARES family codes a Species Admin may draft species edits in: the
    specialty of every CaresApprover record for the user (one user can hold
    several). UDF is the Undefined family only, not a catch-all here.
    """
    if not cur_user.is_authenticated:
        return set()
    return set(CaresApprover.objects.filter(approver=cur_user).values_list('specialty', flat=True))

def user_can_publish_species (cur_user: User):
    """Create/save Species directly with no species to check against (e.g. Add Species). Mirrors user_can_edit_s."""
    if not cur_user.is_authenticated:
        return False
    if cur_user.is_staff or cur_user.is_admin:
        return True
    return cur_user.is_species_admin and getattr(settings, 'SITE_ID', 1) != 2

def user_can_draft_species (cur_user: User, family=None):
    """
    Site 2 Species Admin: may save a species draft for review in *family*
    (any of their families when family is None). Staff and is_admin publish
    directly and never draft, even if they also have is_species_admin.
    """
    if getattr(settings, 'SITE_ID', 1) != 2 or not cur_user.is_authenticated or not cur_user.is_species_admin:
        return False
    if cur_user.is_staff or cur_user.is_admin:
        return False
    families = species_admin_families(cur_user)
    return bool(families) if family is None else family in families

def user_can_review_species_drafts (cur_user: User):
    """Approve/reject species drafts: the species import review rule (staff or is_admin, not the API account)."""
    return user_can_review_species_import(cur_user)

def user_can_manage_species_extras (cur_user: User, species: Species):
    """Collection locations: anyone who can edit the species, plus Site 2 Species Admins for their families."""
    return user_can_edit_s(cur_user, species) or user_can_draft_species(cur_user, species.cares_family)

def user_can_edit_si (cur_user: User, speciesInstance: SpeciesInstance):
    userCanEdit = False
    if cur_user.is_authenticated:
        if cur_user.is_staff:
            userCanEdit = True      
        elif speciesInstance.user == cur_user:
            userCanEdit = True
    return userCanEdit

def user_can_edit_srl (cur_user: User, speciesReferenceLink: SpeciesReferenceLink):
    userCanEdit = False
    if cur_user.is_authenticated:
        if cur_user.is_staff:
            userCanEdit = True
        elif speciesReferenceLink.user == cur_user:
            userCanEdit = True
    return userCanEdit

def user_can_edit_sc (cur_user: User, speciesComment: SpeciesComment):
    userCanEdit = False
    if cur_user.is_authenticated:
        if cur_user.is_staff:
            userCanEdit = True
        elif speciesComment.user == cur_user:
            userCanEdit = True
    return userCanEdit

def user_can_edit_sml (cur_user: User, speciesMaintenanceLog: SpeciesMaintenanceLog):
    userCanEdit = False
    if cur_user.is_authenticated:
        if cur_user.is_staff:
            userCanEdit = True       
        else:
            # allow all contributors to edit/delete
            userCanEdit = speciesMaintenanceLog.speciesInstances.filter(user=cur_user).exists()
    return userCanEdit

def user_can_edit_club (cur_user: User, club: AquaristClub):
    userCanEdit = False
    if cur_user.is_authenticated:    
        if cur_user.is_staff:
            userCanEdit = True
        else:
            print ('user_can_edit_club: seeing if member exists')
            try:
                member = AquaristClubMember.objects.get(user=cur_user, club=club) 
                if (member.is_club_admin or member.is_cares_admin):
                    userCanEdit = True
                    print ('Club Member is club admin: ' + cur_user.username)
            except ObjectDoesNotExist:
                pass # user is not a member 
                print ('Club Member not found: ' + cur_user.username + ' can join')
            except MultipleObjectsReturned:
                error_msg = "Club Members: duplicate members found!"
                print ('Error multiple objects found AquaristClubMember: ' + cur_user.username)
                logger.error('Club edit check: multiple entries found for %s', cur_user.username)
    return userCanEdit


def user_can_edit_cares_reg (cur_user: User, caresReg: CaresRegistration):
    """
    Staff/admin/species-admin can always edit. Otherwise, a CaresApprover can
    edit only registrations that are actually theirs to approve: either they
    are the approver already assigned to this registration (cares_approver),
    or they hold a CaresApprover record whose specialty matches this
    registration's species' CaresFamily (or is the 'UDF'/Undefined catch-all
    specialty) — mirrors get_notification_approvers' matching so anyone who
    gets notified about a registration can also act on it. is_species_admin
    is a separate, broader "edit all Species" flag and is NOT required to be
    a CaresApprover — a CaresApprover need not also have it set.
    """
    if not cur_user.is_authenticated:
        return False
    if cur_user.is_staff or cur_user.is_admin or cur_user.is_species_admin:
        return True
    if caresReg.cares_approver and caresReg.cares_approver.approver == cur_user:
        return True
    species = caresReg.species
    if species is not None:
        return CaresApprover.objects.filter(approver=cur_user).filter(
            Q(specialty=species.cares_family) | Q(specialty='UDF')
        ).exists()
    return False

def user_is_club_member (cur_user: User, club: AquaristClub):
    user_is_member = False
    if cur_user.is_authenticated:    
        try:
            member = AquaristClubMember.objects.get(user=cur_user, club=club, membership_approved=True) 
            user_is_member = True
            print ('Club Member found: ' + cur_user.username)
        except ObjectDoesNotExist:
            pass # user is not a member 
        except MultipleObjectsReturned:
            error_msg = "Club Members: duplicate members found!"
            print ('Error multiple objects found AquaristClubMember: ' + cur_user.username)
            logger.error('Club member check: multiple entries found for %s', cur_user.username)
    return user_is_member

def user_is_pending_club_member (cur_user: User, club: AquaristClub):
    user_is_pending = False
    if cur_user.is_authenticated:    
        try:
            member = AquaristClubMember.objects.get(user=cur_user, club=club, membership_approved=False) 
            user_is_pending = True
            print ('Club Member found: ' + cur_user.username)
        except ObjectDoesNotExist:
            pass # user is not a pending member 
        except MultipleObjectsReturned:
            error_msg = "Club Members: duplicate members found!"
            print ('Error multiple objects found AquaristClubMember: ' + cur_user.username)
            logger.error('Club member check: multiple entries found for %s', cur_user.username)
    return user_is_pending


def get_sml_available_collaborators (speciesMaintenanceLog: SpeciesMaintenanceLog):
    species = speciesMaintenanceLog.species
    collaborators = speciesMaintenanceLog.collaborators.all()
    allSpeciesInstances = SpeciesInstance.objects.filter(species=species, currently_keep=True)
    available_collaborators = []
    for speciesInstance in allSpeciesInstances:
        if speciesInstance.user not in collaborators:
            if speciesInstance.user not in available_collaborators:
                available_collaborators.append (speciesInstance.user)
    return available_collaborators

def get_sml_collaborator_choices (speciesMaintenanceLog: SpeciesMaintenanceLog):
    species = speciesMaintenanceLog.species
    speciesInstances = SpeciesInstance.objects.filter(species=species, currently_keep=True)
    collaborators = speciesMaintenanceLog.collaborators.all()
    choices = []
    for speciesInstance in speciesInstances:
        choice = (str(speciesInstance.user.id), speciesInstance.user.username)
        if choice not in choices and speciesInstance.user not in collaborators:
            choices.append(choice)
    return choices

def get_sml_available_speciesInstances (speciesMaintenanceLog: SpeciesMaintenanceLog):
    species = speciesMaintenanceLog.species
    collaborators = speciesMaintenanceLog.collaborators.all()
    curSpeciesInstances = speciesMaintenanceLog.speciesInstances.all()
    allSpeciesInstances = SpeciesInstance.objects.filter(species=species, currently_keep=True)
    available_speciesInstances = []
    for speciesInstance in allSpeciesInstances:
        if speciesInstance not in curSpeciesInstances and speciesInstance.user in collaborators:
            available_speciesInstances.append (speciesInstance)
    return available_speciesInstances

def get_sml_speciesInstance_choices (speciesMaintenanceLog: SpeciesMaintenanceLog):
    species = speciesMaintenanceLog.species
    groupSpeciesInstances = speciesMaintenanceLog.speciesInstances.all()
    collaborators = speciesMaintenanceLog.collaborators.all()
    speciesInstances = SpeciesInstance.objects.filter(species=species, currently_keep=True)
    choices = []
    for speciesInstance in speciesInstances:
        choice = (speciesInstance.id, speciesInstance.name)
        if choice not in choices and speciesInstance not in groupSpeciesInstances and speciesInstance.user in collaborators:
            choices.append(choice)
    return choices

def validate_sml_collection (speciesMaintenanceLog: SpeciesMaintenanceLog):
    return True

### security checks on text and url importing ###

ALLOWED_TAGS = ['b', 'i', 'u', 'em', 'strong', 'a']
ALLOWED_ATTRIBUTES = { 'a': ['href', 'title', 'rel'], }

def sanitize_text(input_text):
    safe_text = bleach.clean(input_text, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, strip=True )
    return safe_text      # prevents XSS injection


def validate_url(url):
    url = str(url).strip()
    parsed = urlparse(url)
    if parsed.scheme not in ['http', 'https']:
        raise ValidationError('Only http and https URLs are allowed.')
    if not parsed.netloc:
        raise ValidationError('Invalid URL!')
    return None


def get_youtube_embedded_id(video_url):
    # Find matching url pattern - YouTube ID is alwasy 11 chars
    patterns = [
        r'(?:youtube\.com\/watch\?v=)([a-zA-Z0-9_-]{11})',
        r'(?:youtu\.be\/)([a-zA-Z0-9_-]{11})',
        r'(?:youtube\.com\/embed\/)([a-zA-Z0-9_-]{11})',
    ]
    for pattern in patterns:
        match = re.search(pattern, video_url)
        if match:
            return match.group(1)
    return None

def get_youtube_embedded_url_from_id(video_id):
    if video_id:
        video_url = f"https://www.youtube.com/embed/{video_id}"
        return video_url
    return None

def processVideoURL (video_url_field: URLField):
    print ('Processing video url: ' + str(video_url_field))
    video_id = get_youtube_embedded_id(video_url_field)
    print ('YouTube video ID: ' + str(video_id))
    video_url = None
    if (video_id):
        video_url = get_youtube_embedded_url_from_id (video_id)
        print ('Revised video URL: ' + str(video_url))
    return video_url

### validate and clean-normalize social media urls ###

def normalize_url(url):
    if not url:
        return None
    url = url.strip()
    if not url:
        return None   
    if not url.startswith(('http://', 'https://')):
        url = f'https://{url}'
    if url.startswith('http://'):
        url = url.replace('http://', 'https://', 1)
    return url

# the following validation methods utilize 'urlparse' 
# e.g. the url "https://www.instagram.com/username?ref=badge"
# yields the following for 'parsed = urlparse(url)'
# ParseResult(scheme='https', netloc='www.instagram.com', path='/username',
#             params='', query='ref=badge', fragment='')
# netloc is what needs to match social media domains

def validate_normalize_instagram_url(url):
    # netloc must be 'instagram.com' or 'instagr.am'
    url = normalize_url(url)
    if not url:
        return None
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.split(':')[0].lower()  # Remove port if present
        if domain.startswith('www.'):
            domain = domain[4:]  # Remove 'www.'
        if domain.startswith('m.'):
            domain = domain[2:]  # Remove 'm.'
        print('Domain is ' + str(domain))
        if domain not in ('instagram.com', 'instagr.am'):
            return None
    except:
        return None
    return url
    # if not url:
    #     return None
    # try:
    #     parsed = urlparse(url)
    #     #domain = parsed.netloc.split(':')[0].lower().replace('www.', '').replace('m.', '') - covers cases with ports e.g. :8080
    #     domain = parsed.netloc.lower().replace('www.', '').replace('m.', '')
    #     print ('Domain is ' + str(domain))
    #     if domain not in ('instagram.com', 'instagr.am'):
    #         return None
    # except:
    #     return None
    # return url


def validate_normalize_facebook_url(url):
    # netloc must be 'facebook.com' or 'fb.com'
    url = normalize_url(url)
    if not url:
        return None
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower().replace('www.', '').replace('m.', '')
        if domain not in ('facebook.com', 'fb.com'):
            return None
    except:
        return None
    return url


def validate_normalize_youtube_url(url):
    # netloc must be 'youtube.com' or 'youtu.be'
    url = normalize_url(url)
    if not url:
        return None
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower().replace('www.', '').replace('m.', '')
        if domain not in ('youtube.com', 'youtu.be'):
            return None
    except:
        return None
    return url
 
    

def find_species_by_name(name):
    """
    Look up a Species by name, normalizing quotes/whitespace first and then
    matching case-insensitively. Returns the matching Species, or None.

    The single shared replacement for the scattered name__iexact / name=
    lookups that used to be spread across sync, CSV import, and views - see
    PASS1_SCOPE.md section 3.3 for the full list of call sites this replaces.
    """
    normalized = normalize_species_text(name)
    if not normalized:
        return None
    try:
        return Species.objects.get(name__iexact=normalized)
    except Species.DoesNotExist:
        return None
    except MultipleObjectsReturned:
        match = Species.objects.filter(name__iexact=normalized).order_by('pk').first()
        logger.warning(
            'find_species_by_name: multiple species match "%s" case-insensitively; using id=%s.',
            normalized, match.id if match else None,
        )
        return match
