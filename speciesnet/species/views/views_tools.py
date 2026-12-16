"""
Admin tools views: database utilities, cleanup functions, admin dashboards
Restricted to staff/admin users only
"""

## TODO Review ALL  if request.method == 'POST': statements and confirm/add else to handle validation feedback to user if bad data entered

from .base import *
import csv
from io import TextIOWrapper
from django.core.management import call_command
from django.core.paginator import Paginator
from django.http import Http404
from pending_actions.models import PendingAction
from pending_actions.tasks import send_action_email
from species.services.bap_service import find_bap_genus_missing_example_species
from species.services import cares_update_service
from species.services import species_instance_update_service

### Species Reports

def speciesProfilesWithPhotos(request):
    species_with_photos = Species.objects.exclude(species_image__in=['', None])
    context = {'species_with_photos': species_with_photos}
    return render(request, 'species/speciesProfilesWithPhotos.html', context)


### Species Instances with Photos 

@login_required(login_url='login')
def speciesInstancesWithPhotos(request):
    # Admin tool — sees everything, including proxy accounts.
    if not user_can_edit(request.user):
        raise PermissionDenied()
    si_with_photos = SpeciesInstance.objects.exclude(aquarist_species_image__in=['', None])
    context = {'si_with_photos': si_with_photos}
    return render(request, 'species/speciesInstancesWithPhotos.html', context)


### Species Instance Labels (QR Codes)

@login_required(login_url='login')
def speciesInstancesWithLabels(request):
    si_labels = SpeciesInstanceLabel.objects.all()
    context = {'si_labels': si_labels}
    return render(request, 'species/speciesInstancesWithLabels.html', context)



### Species Instance Reports

@login_required(login_url='login')
def speciesInstancesWithVideos(request):
    """
    View all species instances that have YouTube videos
    """
    # Admin tool — sees everything, including proxy accounts.
    if not user_can_edit(request.user):
        raise PermissionDenied()

    # Need to filter on both null and empty string cases - so use an exclude set
    speciesInstances = SpeciesInstance.objects.exclude(
        Q(aquarist_species_video_url__isnull=True) |
        Q(aquarist_species_video_url='')
    )

    if request.user.is_authenticated:
        logger.info('User %s visited speciesInstancesWithVideos page.', request.user.username)
    else:
        logger.info('Anonymous user visited speciesInstancesWithVideos page.')
    
    context = {'speciesInstances': speciesInstances}
    return render(request, 'species/speciesInstancesWithVideos.html', context)


@login_required(login_url='login')
def speciesInstancesWithLogs(request):
    """
    View all species instances that have log entries
    """
    # Admin tool — sees everything, including proxy accounts.
    if not user_can_edit(request.user):
        raise PermissionDenied()

    log_entries = SpeciesInstanceLogEntry.objects.all()
    speciesInstances = []
    
    for log_entry in log_entries: 
        speciesInstance = log_entry.speciesInstance
        if speciesInstance not in speciesInstances:
            speciesInstances.append(speciesInstance)
    
    speciesInstancesEmpty = len(speciesInstances) == 0
    
    if request.user.is_authenticated:
        logger.info('User %s visited speciesInstancesWithLogs page.', request.user.username)
    else:
        logger.info('Anonymous user visited speciesInstancesWithLogs page.')
    
    context = {
        'speciesInstances':  speciesInstances,
        'speciesInstancesEmpty': speciesInstancesEmpty
    }
    return render(request, 'species/speciesInstancesWithLogs.html', context)


@login_required(login_url='login')
def speciesInstancesWithEmptyLogs(request):
    """
    View and clean up species instances with logging enabled but no log entries
    Admin can bulk disable logging for these instances
    """
    if not user_can_edit(request.user):
        raise PermissionDenied()
    
    # Leverage a single query utilizing the reverse lookup related_name - filtering on the null case
    speciesInstances = SpeciesInstance.objects.filter(
        enable_species_log=True,
        species_instance_log_entries__isnull=True
    )
    
    # Optional action to clear all empty log speciesInstance.enable_species_log flags
    if request.method == 'POST':
        print('Clearing empty speciesInstance logs .. .')
        if request.POST.get('action') == 'clear_flags':
            si_list = list(speciesInstances)  # Triggers django's lazy querysets
            count = len(si_list)  # Gets length without query being executed twice
            
            for speciesInstance in si_list: 
                speciesInstance.enable_species_log = False
                speciesInstance.save()
                logger.info('Cleanup: speciesInstance %s (%s) has empty log, enable_species_log reset to False',
                           speciesInstance.name, speciesInstance.id)
            
            logger.info('Admin user %s cleared %d empty speciesInstanceLogs', request.user.username, count)
            messages.success(request, f'Successfully disabled logging for {count} species instances.')
            return redirect('speciesInstancesWithEmptyLogs')
    
    context = {'speciesInstances':  speciesInstances}
    return render(request, 'species/speciesInstancesWithEmptyLogs.html', context)


### Admin Tools Pages

def _tools_context():
    """Shared by tools and tools2 so site-specific sections hide the same way on both pages."""
    return {'is_cares_site': getattr(settings, 'SITE_ID', 1) == 2}


def tools(request):
    """
    Main admin tools dashboard - collection of utilities for CSV import/export and DB maintenance
    """
    cur_user = request.user
    userCanEdit = False
    
    if cur_user.is_staff:
        userCanEdit = True
    
    if not userCanEdit: 
        raise PermissionDenied()
    
    logger.info('Admin user %s visited tools page', request.user.username)
    return render(request, 'species/tools.html', _tools_context())


def tools2(request):
    """
    Secondary admin tools page - additional utilities
    """
    cur_user = request.user
    userCanEdit = False
    
    if cur_user.is_staff:
        userCanEdit = True
    
    if not userCanEdit:
        raise PermissionDenied()
    
    logger.info('Admin user %s visited tools2 page', request.user.username)
    return render(request, 'species/tools2.html', _tools_context())


### DB text field integrity cleanup - eliminate use of NULL with search-replace of NULL with empty text strings
### This requires an immediate DB migration to enforce the pattern of no-NULL text field usage

from django.apps import apps
from django.db import models, transaction

def db_null_text_integrity_cleanup (modify_db=False):

    # All field types that store text and should use blank=True not null=True
    TEXT_FIELD_TYPES = (
        models.CharField,
        models.TextField,
        models.URLField,
        models.EmailField,
        models.SlugField,
        models.FileField,
        models.ImageField,
        models.FilePathField,
        models.GenericIPAddressField,
    )
    
    results = []
    total_nulls = 0
    total_fixed = 0
    checked_count = 0
    mode = "DRY_RUN" 
    if modify_db:
          mode = "FIXING"

    print(f"\n{'='*70}")   # Outputs a string of ========= ... 70x
    print(f"  {mode}:  Checking all text-based fields for NULL values")
    print(f"{'='*70}\n")
    
    for model in apps.get_models():
        # Find all text fields with null=True
        text_fields = [
            field for field in model._meta.get_fields()
            if isinstance(field, TEXT_FIELD_TYPES)
            #and getattr(field, 'null', False)  # Only check fields with null=True
            #and hasattr(field, 'name')  # Skip reverse relations
        ]
        if not text_fields:
            continue
            
        # Check each field for NULLs
        for field in text_fields:
            checked_count += 1
            field_type = field.__class__.__name__
            filter_kwargs = {f'{field.name}__isnull': True}
            
            try:
                null_count = model.objects.filter(**filter_kwargs).count()
                
                if null_count > 0:
                    total_nulls += null_count
                    
                    results.append({
                        'model': f'{model._meta.app_label}.{model._meta. object_name}',
                        'field': field. name,
                        'field_type': field_type,
                        'count': null_count,
                    })
                    
                    if not modify_db:
                        print(f"ISSUE:  {model._meta.app_label}.{model._meta. object_name}. {field.name} ({field_type}): {null_count} NULLs found")
                    else:
                        # write '' to NULLs 
                        with transaction.atomic():
                            update_kwargs = {field.name: ''}
                            fixed = model.objects.filter(**filter_kwargs).update(**update_kwargs)
                            total_fixed += fixed
                            print(f"SUCCESS: {model._meta.app_label}.{model._meta.object_name}.{field.name} ({field_type}): Fixed {fixed} NULLs")
                else:
                    # Optional: print clean fields too
                    # print(f"SUCCESS: {model._meta.app_label}. {model._meta.object_name}.{field.name} ({field_type}): Clean")
                    pass
                    
            except Exception as e: 
                print(f"ERROR: Error processing {model._meta.app_label}.{model._meta.object_name}.{field.name}: {e}")
    
    # Summary
    print("\n" + "="*70) # Outputs a string of ========= ... 70x
    if not modify_db:
        if total_nulls == 0:
            print("SUCCESS: No NULL values found in any text-based fields!")
            print("SUCCESS: Your database is clean!")
        else:
            print(f"SUMMARY: Found {total_nulls} NULL values across {len(results)} fields")
    else:
        if total_fixed == 0:
            print("SUCCESS: Nothing to do! No NULLs to fix - database is clean!")
        else:
            print(f"SUCCESS: Fixed {total_fixed} NULL values across {len(results)} fields")
            print("\nAffected fields:")
            for result in results:
                print(f"  - {result['model']}.{result['field']} ({result['field_type']}): {result['count']} fixed")
    
    print("="*70 + "\n")
    
    return results

def initialize_cares_species_fields():
    
    cares_species = Species.objects.filter(render_cares=True)
    species_count = 0
    unmapped_category_count = 0
    unmapped_redlist_count = 0
    for species in cares_species: 
        species_count = species_count + 1
        if species.cares_classification == Species.CaresStatus.EXTINCT_IN_WILD:
            species.iucn_red_list = Species.IucnRedList.EXTINCT_IN_WILD
        elif species.cares_classification == Species.CaresStatus.CRIT_ENDANGERED:
            species.iucn_red_list = Species.IucnRedList.CRIT_ENDANGERED
        elif species.cares_classification == Species.CaresStatus.ENDANGERED:
            species.iucn_red_list = Species.IucnRedList.ENDANGERED            
        elif species.cares_classification == Species.CaresStatus.NEAR_THREATENED:
            species.iucn_red_list = Species.IucnRedList.NEAR_THREATENED           
        elif species.cares_classification == Species.CaresStatus.VULNERABLE:
            species.iucn_red_list = Species.IucnRedList.VULNERABLE           
        else:
            print ('CARES Species not mapped to IUCN Red List: ' + species.name) 
            unmapped_redlist_count = unmapped_redlist_count + 1

        if species.category == Species.Category.ANABATIDS:
            species.cares_family = Species.CaresFamily.ANABANTIDS
        elif species.category == Species.Category.CATFISH:
            species.cares_family = Species.CaresFamily.LORICARIIDAE
        elif species.category == Species.Category.CHARACINS:
            species.cares_family = Species.CaresFamily.CHARACINS
        elif species.category == Species.Category.CICHLIDS:
            species.cares_family = Species.CaresFamily.CICHLIDS
        elif species.category == Species.Category.CYPRINIDS:
            species.cares_family = Species.CaresFamily.CYPRINDAE
        elif species.category == Species.Category.KILLIFISH:
            species.cares_family = Species.CaresFamily.KILLIFISH
        elif species.category == Species.Category.LOACHES:
            species.cares_family = Species.CaresFamily.LOACHES
        else:
            print ('CARES Species not mapped to Cares Family: ' + species.name) 
            unmapped_category_count = unmapped_category_count + 1

        species.save()

    message_text = 'Cares Migration (total: (' + str(species_count) + ') (unmapped category: ' + str(unmapped_category_count) + ') (unmapped redlist: (' + str(unmapped_redlist_count) + ')'
    print (message_text)
    return 

@login_required(login_url='login')
def enforceSpeciesNameSingleQuotes(request):
    """
    Species name consistency utility: replaces all curly/smart quote variants
    in species name and alt_name fields with standard single quotes, then
    displays a summary of every record changed.
    """
    if not user_can_edit(request.user):
        raise PermissionDenied()

    changes = []

    if request.method == 'POST':
        # Unicode quote characters to normalise → straight single quote
        QUOTE_MAP = str.maketrans({
            '\u2018': "'",   # left single quotation mark  '
            '\u2019': "'",   # right single quotation mark '
            '\u201A': "'",   # single low-9 quotation mark ‚
            '\u201B': "'",   # single high-reversed-9      ‛
            '\u0060': "'",   # grave accent                `
            '\u00B4': "'",   # acute accent                ´
            '\u2032': "'",   # prime                       ′
            '\u0022': "'",   # double quote → single       "
            '\u201C': "'",   # left double quotation mark  "
            '\u201D': "'",   # right double quotation mark "
        })

        for species in Species.objects.all():
            original_name     = species.name or ''
            original_alt_name = species.alt_name or ''

            new_name     = original_name.translate(QUOTE_MAP)
            new_alt_name = original_alt_name.translate(QUOTE_MAP)

            fields_updated = []
            if new_name != original_name:
                species.name = new_name
                fields_updated.append('name')
            if new_alt_name != original_alt_name:
                species.alt_name = new_alt_name
                fields_updated.append('alt_name')

            if not fields_updated:
                continue

            species.save(update_fields=fields_updated)

            changes.append({
                'id':            species.id,
                'original_name': original_name,
                'new_name':      new_name,
                'fields':        ', '.join(fields_updated),
            })
            logger.info(
                'Admin %s: enforced single quotes on species id=%d "%s" → "%s" (fields: %s)',
                request.user.username, species.id, original_name, new_name, ', '.join(fields_updated),
            )

    context = {'changes': changes}
    return render(request, 'species/tools/enforceSpeciesNameSingleQuotes.html', context)


@login_required(login_url='login')
def fixBapGenusMissingExampleSpecies(request):
    """
    Every BapGenus should always have a valid example_species (set at
    creation time), but example_species is on_delete=SET_NULL, so deleting a
    Species can silently leave a BapGenus behind with none. Scans for any
    BapGenus with a null example_species and, on POST, backfills each from
    another Species sharing its genus name.
    """
    if not request.user.is_staff:
        raise PermissionDenied()

    if request.method == 'POST':
        results = find_bap_genus_missing_example_species(dry_run=False)
        fixed_count = sum(1 for r in results if r['assigned_species'])
        logger.info('Admin user %s ran fixBapGenusMissingExampleSpecies: %d fixed, %d unresolved',
                    request.user.username, fixed_count, len(results) - fixed_count)
    else:
        results = find_bap_genus_missing_example_species(dry_run=True)

    context = {'results': results, 'ran': request.method == 'POST'}
    return render(request, 'species/tools/fixBapGenusMissingExampleSpecies.html', context)


@login_required(login_url='login')
def collectSpeciesData(request):
    """
    Data aggregation tool ** BETA ** needs significant work to be user friendly
    Inputs a species list with csv header: Family, Species
    Scrapes targeted data from Fishbase.se
    Outputs roughly structured csv with heaer: FishBase URL, Distribution, Biology, Conservation Notes, IUCN Status
    """    
    current_user = request.user
    userCanEdit = user_is_admin (request.user)
    if not userCanEdit:
        raise PermissionDenied()

    if request.method == 'POST':
        form = ImportCsvForm(request.POST, request.FILES)
        if form.is_valid():
            import_archive = form.save()
            #TODO sort out mechanims of downloading csv output and displaying progress and/or summary results
            return collect_species_data_as_csv (import_archive, current_user)
            #return HttpResponseRedirect(reverse("importArchiveResults", args=[import_archive.id]))
        
    form = ImportCsvForm()
    return render(request, "species/importSpecies.html", {"form": form})


@login_required(login_url='login')
def collectionLocations(request):
    """
    Admin list view of all SpeciesCollectionLocation entries.
    Filterable by species name. Shows name, species, and is_verified.
    """
    if not (request.user.is_staff or request.user.is_admin):
        raise PermissionDenied()

    species_filter = request.GET.get('species', '').strip()

    locations = SpeciesCollectionLocation.objects.select_related('species').order_by('species__name', 'name')
    if species_filter:
        locations = locations.filter(species__name__icontains=species_filter)

    context = {
        'locations': locations,
        'species_filter': species_filter,
        'total_count': locations.count(),
    }
    return render(request, 'species/collectionLocations.html', context)


@login_required(login_url='login')
def exportSpeciesCollectionLocations(request):
    if not request.user.is_staff:           # exports are staff only
        raise PermissionDenied()

    response = HttpResponse(
        content_type='text/csv',
        headers={'Content-Disposition': export_content_disposition('species_collection_locations')},
    )
    writer = csv.writer(response)
    writer.writerow(['id', 'species_id', 'species_name', 'name', 'created'])

    locations = SpeciesCollectionLocation.objects.select_related('species').all()
    for location in locations:
        writer.writerow([
            location.id,
            location.species_id,
            location.species.name,
            location.name,
            location.created,
        ])

    return response


@login_required(login_url='login')
def importSpeciesCollectionLocations(request):
    if not (request.user.is_staff or request.user.is_admin):
        raise PermissionDenied()

    summary = None
    form = ImportSpeciesCollectionLocationsForm()

    if request.method == 'POST':
        form = ImportSpeciesCollectionLocationsForm(request.POST, request.FILES)
        if form.is_valid():
            created_count = 0
            skipped_count = 0
            error_count = 0
            errors = []

            csv_file = TextIOWrapper(form.cleaned_data['csv_file'].file, encoding='utf-8-sig')
            reader = csv.DictReader(csv_file)
            required_columns = {'species_id', 'species_name', 'name'}

            if not reader.fieldnames or not required_columns.issubset(set(reader.fieldnames)):
                error_count += 1
                errors.append((1, '', 'Missing required CSV columns: species_id, species_name, name'))
            else:
                for row_num, row in enumerate(reader, start=2):
                    species_id_raw = (row.get('species_id') or '').strip()
                    species_name = (row.get('species_name') or '').strip()
                    location_name = (row.get('name') or '').strip()

                    if not species_id_raw or not location_name:
                        error_count += 1
                        errors.append((row_num, species_name, 'Missing required species_id or name'))
                        continue

                    try:
                        species = Species.objects.get(pk=int(species_id_raw))
                    except (ValueError, Species.DoesNotExist):
                        error_count += 1
                        errors.append((row_num, species_name, f'Species not found for species_id={species_id_raw}'))
                        continue

                    duplicate_exists = SpeciesCollectionLocation.objects.filter(
                        species=species,
                        name__iexact=location_name
                    ).exists()
                    if duplicate_exists:
                        skipped_count += 1
                        continue

                    SpeciesCollectionLocation.objects.create(
                        species=species,
                        name=location_name
                    )
                    created_count += 1

            summary = {
                'created': created_count,
                'skipped_duplicates': skipped_count,
                'errors': error_count,
                'error_rows': errors,
            }

    context = {'form': form, 'summary': summary}
    return render(request, 'species/import/importSpeciesCollectionLocations.html', context)


@login_required(login_url='login')
def importSpeciesInstanceCollectionLocations(request):
    if not (request.user.is_staff or request.user.is_admin):
        raise PermissionDenied()

    summary = None
    form = ImportSpeciesInstanceCollectionLocationsForm()

    if request.method == 'POST':
        form = ImportSpeciesInstanceCollectionLocationsForm(request.POST, request.FILES)
        if form.is_valid():
            updated_count = 0
            not_found_count = 0
            error_count = 0
            errors = []

            csv_file = TextIOWrapper(form.cleaned_data['csv_file'].file, encoding='utf-8-sig')
            reader = csv.DictReader(csv_file)
            required_columns = {'species_instance_id', 'name', 'collection_location_name'}

            if not reader.fieldnames or not required_columns.issubset(set(reader.fieldnames)):
                error_count += 1
                errors.append((1, '', 'Missing required CSV columns: species_instance_id, name, collection_location_name'))
            else:
                for row_num, row in enumerate(reader, start=2):
                    si_id_raw = (row.get('species_instance_id') or '').strip()
                    instance_name = (row.get('name') or '').strip()
                    location_name = (row.get('collection_location_name') or '').strip()

                    if not si_id_raw or not location_name:
                        error_count += 1
                        errors.append((row_num, instance_name, 'Missing required species_instance_id or collection_location_name'))
                        continue

                    try:
                        species_instance = SpeciesInstance.objects.select_related('species').get(pk=int(si_id_raw))
                    except (ValueError, SpeciesInstance.DoesNotExist):
                        error_count += 1
                        errors.append((row_num, instance_name, f'SpeciesInstance not found for id={si_id_raw}'))
                        continue

                    location = SpeciesCollectionLocation.objects.filter(
                        species=species_instance.species,
                        name__iexact=location_name
                    ).first()

                    if not location:
                        not_found_count += 1
                        errors.append((row_num, instance_name, f'Collection location not found: {location_name}'))
                        continue

                    species_instance.collection_location = location
                    species_instance.save(update_fields=['collection_location'])
                    updated_count += 1

            summary = {
                'updated': updated_count,
                'not_found': not_found_count,
                'errors': error_count,
                'error_rows': errors,
            }

    context = {'form': form, 'summary': summary}
    return render(request, 'species/import/importSpeciesInstanceCollectionLocations.html', context)

@login_required(login_url='login')
def speciesWithManageCollectionLocations(request):

    if not request.user.is_staff:
        raise PermissionDenied()

    species_list = Species.objects.filter(manage_collection_locations=True).order_by('name')

    logger.info('Admin user %s viewed speciesWithManageCollectionLocations', request.user.username)
    context = {'species_list': species_list}
    return render(request, 'species/tools/speciesWithManageCollectionLocations.html', context)


### Flush Queued Pending-Action Emails (staff-only) ###


@login_required(login_url='login')
def flushPendingActionEmails(request):
    """
    Manually trigger send_action_email for every currently-PENDING PendingAction.
    Useful when verifying the Celery pipeline without waiting for a worker to
    pick messages off the queue, or for re-triggering rows that were queued
    before a worker was running.
    """
    if not request.user.is_staff:
        raise PermissionDenied()

    if request.method == 'POST':
        pending_qs = PendingAction.objects.filter(status=PendingAction.Status.PENDING)
        queued = 0
        for action in pending_qs:
            send_action_email.apply_async(args=[action.id], queue='emails')
            queued += 1
        logger.info('Staff user %s manually re-queued %d pending action email(s)', request.user.username, queued)
        messages.success(request, f'Re-queued {queued} pending action email(s) for sending.')
        return redirect('tools')

    pending_count = PendingAction.objects.filter(status=PendingAction.Status.PENDING).count()
    context = {'pending_count': pending_count}
    return render(request, 'species/tools/flushPendingActionEmails.html', context)


### Aquarist Species Update Campaign (staff-only, Site 1) ###


def _require_staff_site1(request):
    if not request.user.is_staff:
        raise PermissionDenied()
    if getattr(settings, 'SITE_ID', 1) != 1:
        raise Http404('Aquarist Species updates are only available on AquaristSpecies.net.')


@login_required(login_url='login')
def speciesInstanceUpdateCampaign(request):
    """GET previews the Aquarist Species update campaign (sends nothing); POST sends exactly that plan."""
    _require_staff_site1(request)
    data = request.POST if request.method == 'POST' else request.GET
    emails = [email for email in data.getlist('email') if email.strip()]

    if request.method == 'POST':
        if not request.POST.get('confirm'):
            messages.error(request, 'Tick the confirmation box to send the campaign.')
        else:
            result = species_instance_update_service.send_campaign(
                message=request.POST.get('message', '').strip(), created_by=request.user, emails=emails,
            )
            messages.success(request, f"Queued {result['recipient_count']} species update email(s) covering "
                                      f"{result['instance_count']} aquarist species (campaign {result['campaign_id']}).")
            return redirect('tools2')

    plan = species_instance_update_service.plan_campaign(emails=emails)
    context = {
        'plan': plan,
        'message': data.get('message', ''),
        'skipped_rows': [(species_instance_update_service.SKIP_REASONS[reason], count) for reason, count in plan['skipped'].items()
                         if reason != 'not_selected' or plan['limited_to']],
    }
    return render(request, 'species/tools/speciesInstanceUpdateCampaign.html', context)


SPECIES_UPDATE_SORTS = {
    'oldest': ('Oldest update first', lambda row: (row['oldest_update'], row['aquarist_name'].lower())),
    'expires': ('Expires soonest', lambda row: (row['expires_on'] is None, row['expires_on'] or row['oldest_update'].date(),
                                               row['aquarist_name'].lower())),
    'aquarist': ('Aquarist', lambda row: (row['aquarist_name'].lower(), row['user'].id)),
    '-species': ('Most species first', lambda row: (-row['kept_count'], row['aquarist_name'].lower())),
}


@login_required(login_url='login')
def speciesInstanceUpdates(request):
    """
    Staff overview of aquarists with kept species past the review window: who can
    be asked now, what was last asked, and when species expire. Ticked aquarists go
    to the campaign preview as a limited send (gradual rollout and testing).
    """
    _require_staff_site1(request)
    rows = species_instance_update_service.update_overview()
    band_counts = {band: sum(1 for row in rows if row['band'] == band) for band in species_instance_update_service.BAND_LABELS}

    band = request.GET.get('band', '')
    query_text = request.GET.get('q', '').strip()
    sort = request.GET.get('sort', 'oldest')
    if sort not in SPECIES_UPDATE_SORTS:
        sort = 'oldest'

    if band in species_instance_update_service.BAND_LABELS:
        rows = [row for row in rows if row['band'] == band]
    if query_text:
        needle = query_text.lower()
        rows = [row for row in rows if needle in row['aquarist_name'].lower() or needle in row['user'].username.lower()
                or needle in row['email_key']]
    rows.sort(key=SPECIES_UPDATE_SORTS[sort][1])

    page_obj = Paginator(rows, 100).get_page(request.GET.get('page'))
    filter_params = request.GET.copy()
    filter_params.pop('page', None)
    context = {
        'page_obj': page_obj,
        'row_count': len(rows),
        'band_counts': [(key, label, band_counts[key]) for key, label in species_instance_update_service.BAND_LABELS.items()],
        'band_labels': species_instance_update_service.BAND_LABELS,
        'selected_band': band,
        'query_text': query_text,
        'sort': sort,
        'sort_options': [(key, label) for key, (label, _) in SPECIES_UPDATE_SORTS.items()],
        'filter_query': filter_params.urlencode(),
        'review_days': species_instance_update_service.review_days(),
        'request_grace_days': species_instance_update_service.REQUEST_GRACE_DAYS,
        'expire_after_requests': species_instance_update_service.EXPIRE_AFTER_REQUESTS,
    }
    return render(request, 'species/tools/speciesInstanceUpdates.html', context)


### CARES Registration Update Campaigns (staff-only, Site 2) ###


def _require_staff_site2(request):
    if not request.user.is_staff:
        raise PermissionDenied()
    if getattr(settings, 'SITE_ID', 1) != 2:
        raise Http404('CARES update campaigns are only available on the CARES site.')


def _positive_int(value, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _selected_club_ids(data):
    return sorted({club_id for club_id in (_positive_int(value, None) for value in data.getlist('club_id')) if club_id})


@login_required(login_url='login')
def caresUpdateCampaignIndividual(request):
    """GET previews the individual campaign (sends nothing); POST sends exactly that plan."""
    _require_staff_site2(request)
    data = request.POST if request.method == 'POST' else request.GET
    interval_days = _positive_int(data.get('interval_days'), cares_update_service.review_days())
    emails = [email for email in data.getlist('email') if email.strip()]

    if request.method == 'POST':
        if not request.POST.get('confirm'):
            messages.error(request, 'Tick the confirmation box to send the campaign.')
        else:
            result = cares_update_service.send_individual_campaign(
                interval_days, message=request.POST.get('message', '').strip(), created_by=request.user, emails=emails,
            )
            messages.success(request, f"Queued {result['recipient_count']} CARES update email(s) covering "
                                      f"{result['registration_count']} registration(s) (campaign {result['campaign_id']}).")
            return redirect('tools2')

    plan = cares_update_service.plan_individual_campaign(interval_days, emails=emails)
    context = {'plan': plan, 'message': data.get('message', '')}
    return render(request, 'species/tools/caresUpdateCampaignIndividual.html', context)


@login_required(login_url='login')
def caresUpdateCampaignLiaison(request):
    """GET previews the liaison follow-up campaign (sends nothing); POST sends exactly that plan."""
    _require_staff_site2(request)
    data = request.POST if request.method == 'POST' else request.GET
    follow_up_of = data.get('follow_up_of') or None
    include_all = data.get('include_all') == 'on'
    interval_days = _positive_int(data.get('interval_days'), None)
    club_ids = _selected_club_ids(data)

    if request.method == 'POST':
        if not request.POST.get('confirm'):
            messages.error(request, 'Tick the confirmation box to send the campaign.')
        else:
            result = cares_update_service.send_liaison_campaign(
                follow_up_of, include_all, interval_days,
                message=request.POST.get('message', '').strip(), created_by=request.user, club_ids=club_ids,
            )
            if result['error']:
                messages.error(request, result['error'])
            else:
                messages.success(request, f"Queued {result['club_count']} club liaison email(s) covering "
                                          f"{result['registration_count']} registration(s) (campaign {result['campaign_id']}).")
                return redirect('tools2')

    plan = cares_update_service.plan_liaison_campaign(follow_up_of, include_all, interval_days, club_ids=club_ids)
    context = {
        'plan': plan,
        'campaigns': cares_update_service.individual_campaigns(),
        'message': data.get('message', ''),
        'limited_clubs': AquaristClub.objects.filter(pk__in=club_ids).order_by('name') if club_ids else [],
    }
    return render(request, 'species/tools/caresUpdateCampaignLiaison.html', context)


CARES_UPDATE_SORTS = {
    'review': ('Last review, oldest first', lambda row: (row['anchor'], row['species_name'])),
    '-review': ('Last review, newest first', lambda row: (-row['anchor'].toordinal(), row['species_name'])),
    'requested': ('Date requested, oldest first', lambda row: (row['registration'].date_requested, row['species_name'])),
    '-requested': ('Date requested, newest first', lambda row: (-row['registration'].date_requested.timestamp(), row['species_name'])),
    'aquarist': ('Aquarist', lambda row: (row['registration'].aquarist_name.lower(), row['species_name'])),
}


@login_required(login_url='login')
def caresRegistrationUpdates(request):
    """
    Staff overview of registrations past the review window: when each expires or
    closes and what was last asked. Ticked aquarists or clubs go to the campaign
    preview pages as a limited send.
    """
    _require_staff_site2(request)
    rows = cares_update_service.update_overview()
    band_counts = {band: sum(1 for row in rows if row['band'] == band) for band in cares_update_service.BAND_LABELS}
    clubs = sorted({row['registration'].affiliate_club for row in rows if row['registration'].affiliate_club},
                   key=lambda club: club.name.lower())

    band = request.GET.get('band', '')
    club_id = _positive_int(request.GET.get('club'), None)
    query_text = request.GET.get('q', '').strip()
    sort = request.GET.get('sort', 'review')
    if sort not in CARES_UPDATE_SORTS:
        sort = 'review'

    if band in cares_update_service.BAND_LABELS:
        rows = [row for row in rows if row['band'] == band]
    if club_id:
        rows = [row for row in rows if row['registration'].affiliate_club_id == club_id]
    if query_text:
        needle = query_text.lower()
        rows = [row for row in rows if needle in row['species_name'].lower()
                or needle in (row['registration'].aquarist_name or '').lower() or needle in row['email_key']]
    rows.sort(key=CARES_UPDATE_SORTS[sort][1])

    page_obj = Paginator(rows, 100).get_page(request.GET.get('page'))
    filter_params = request.GET.copy()
    filter_params.pop('page', None)
    context = {
        'page_obj': page_obj,
        'row_count': len(rows),
        'band_counts': band_counts,
        'band_labels': cares_update_service.BAND_LABELS,
        'clubs': clubs,
        'selected_band': band,
        'selected_club': club_id,
        'query_text': query_text,
        'sort': sort,
        'sort_options': [(key, label) for key, (label, _) in CARES_UPDATE_SORTS.items()],
        'filter_query': filter_params.urlencode(),
        'review_days': cares_update_service.review_days(),
        'expire_days': settings.CARES_REG_EXPIRE_DAYS,
        'close_days': settings.CARES_REG_CLOSE_DAYS,
        'expiring_soon_days': cares_update_service.EXPIRING_SOON_DAYS,
        'request_grace_days': cares_update_service.REQUEST_GRACE_DAYS,
    }
    return render(request, 'species/tools/caresRegistrationUpdates.html', context)


################ Danger Will Robinson ###########################################

def dirtyDeedMigrateWorkingRegistrations(modify_db=False):
    cur_registrations = CaresRegistration.objects.all()
    for reg in cur_registrations:
        reg_name  = reg.aquarist.first_name + ' ' + reg.aquarist.last_name
        reg_email = reg.aquarist.email
        print ('Reg Migration: ' + reg_name + ' | ' + reg_email)
        if modify_db:
            reg.aquarist_email = reg_email
            reg.aquarist_name  = reg_name
            reg.save()
    return


# def dirtyDeedMigrateCaresClassifications ():
#     species_set = Species.objects.all()
#     for species in species_set:
 
#         if species.cares_classification == Species.CaresStatus.CRIT_ENDANGERED:
#             species.cares_classification = Species.CaresStatus.CARES_CRIT_ENDGR
#             species.save()
#         elif species.cares_classification == Species.CaresStatus.ENDANGERED:
#             species.cares_classification = Species.CaresStatus.CARES_ENDANGERED 
#             species.save()            
#         elif species.cares_classification == Species.CaresStatus.VULNERABLE:
#             species.cares_classification = Species.CaresStatus.CARES_VULNERABLE 
#             species.save()
#         elif species.cares_classification == Species.CaresStatus.NEAR_THREATENED:
#             species.cares_classification = Species.CaresStatus.CARES_NEAR_THREAT  
#             species.save()
#         elif species.cares_classification == Species.CaresStatus.EXTINCT_IN_WILD:
#             species.cares_classification = Species.CaresStatus.CARES_EXT_IN_WILD
#             species.save()
#         else:
#             print ('Dirty Deed Cleanup - checked CARES Classification no change for ' + species.name)                            
#     return  

def dirtyDeedCleanBogusAssessmentDates():
    clear_cares_date_species_set = Species.objects.filter(cares_assessment_date='1900-01-01')
    for species in clear_cares_date_species_set:
        species.cares_assessment_date = None
        species.save()
        print ('Dirty Deed Cleanup - set cares_assessment_date to None for ' + species.name)

    clear_iucn_date_species_set = Species.objects.filter(iucn_assessment_date='1900-01-01')
    for species in clear_iucn_date_species_set:
        species.iucn_assessment_date = None
        species.save()
        print ('Dirty Deed Cleanup - set iucn_assessment_date to None for ' + species.name)


def _dirtyDeedScrubEmail(raw_email, prefix, max_len):
    """Prefix an email's local part, trimming the LOCAL part (never the domain) so it still fits max_len."""
    if not raw_email or '@' not in raw_email:
        return raw_email
    local, _, domain = raw_email.partition('@')
    new_local = prefix + local
    overflow = len(new_local) + 1 + len(domain) - max_len
    if overflow > 0:
        new_local = new_local[:-overflow] if len(new_local) > overflow else new_local[:1]
    return f'{new_local}@{domain}'


def dirtyDeedScrubNonAdminUsersForTesting(modify_db=False):
    """
    One-time prep for a prod-backup DB being readied for test/staging use: prepend
    'stg_' to every NON-admin user's username/first_name/last_name/email — and the
    matching allauth EmailAddress row — so nobody gets emailed or logged in as by
    accident. Admin-type accounts (is_admin, is_staff, is_species_admin, is_superuser)
    are left untouched on purpose, leaving a short, known list to hand-edit for test
    setup. Also scrubs the CARES/feedback/club email fields that live outside the
    User table entirely.

    Idempotent — skips anything already prefixed 'stg_', so running this twice by
    accident is a no-op the second time. modify_db=False (default) only prints what
    WOULD change; set modify_db=True once the printed preview looks right.
    """
    from allauth.account.models import EmailAddress
    from species.models import SpeciesFeedback, AquaristClubEmailAlias

    PREFIX = 'stg_'
    USER_EMAIL_MAX_LEN = 50   # User.email / CaresRegistration.aquarist_email / AquaristClub.cares_liason_email

    def scrub_email(raw_email, max_len=USER_EMAIL_MAX_LEN):
        return _dirtyDeedScrubEmail(raw_email, PREFIX, max_len)

    admin_users = User.objects.filter(
        Q(is_admin=True) | Q(is_staff=True) | Q(is_species_admin=True) | Q(is_superuser=True)
    )
    non_admin_users = User.objects.exclude(
        Q(is_admin=True) | Q(is_staff=True) | Q(is_species_admin=True) | Q(is_superuser=True)
    ).exclude(username__startswith=PREFIX)

    print(f'dirtyDeed scrub: {admin_users.count()} admin-type user(s) left untouched.')
    print(f'dirtyDeed scrub: {non_admin_users.count()} non-admin user(s) to scrub.')

    touched_user_ids = []
    for user in non_admin_users:
        old_email = user.email
        user.username = PREFIX + user.username
        if user.first_name:
            user.first_name = PREFIX + user.first_name
        if user.last_name:
            user.last_name = PREFIX + user.last_name
        user.email = scrub_email(user.email)
        print(f'dirtyDeed scrub user: {user.username} | {old_email} -> {user.email}')
        if modify_db:
            try:
                user.save()
                touched_user_ids.append(user.id)
            except IntegrityError as exc:
                print(f'dirtyDeed scrub user SKIPPED (integrity error, needs manual fix): {old_email} - {exc}')

    if modify_db and touched_user_ids:
        # Keep the cached CaresApprover display name in sync with the scrubbed User.
        for approver in CaresApprover.objects.filter(approver_id__in=touched_user_ids).select_related('approver'):
            approver.name = f'{approver.approver.first_name} {approver.approver.last_name}'.strip()
            approver.save()
            print(f'dirtyDeed scrub: refreshed CaresApprover.name -> {approver.name}')

        for email_row in EmailAddress.objects.filter(user_id__in=touched_user_ids):
            old_email = email_row.email
            email_row.email = scrub_email(old_email)
            email_row.save()
            print(f'dirtyDeed scrub allauth EmailAddress: {old_email} -> {email_row.email}')

    # CaresRegistration has no FK back to a User at all (anonymous aquarists are
    # allowed) - no admin exception applies here, always scrub when non-blank.
    cares_regs = CaresRegistration.objects.exclude(
        Q(aquarist_email__isnull=True) | Q(aquarist_email='')
    ).exclude(aquarist_email__startswith=PREFIX)
    print(f'dirtyDeed scrub: {cares_regs.count()} CaresRegistration aquarist record(s) to scrub.')
    for reg in cares_regs:
        old_email = reg.aquarist_email
        if reg.aquarist_name:
            reg.aquarist_name = PREFIX + reg.aquarist_name
        reg.aquarist_email = scrub_email(reg.aquarist_email)
        print(f'dirtyDeed scrub CaresRegistration: {old_email} -> {reg.aquarist_email}')
        if modify_db:
            reg.save()

    # SpeciesFeedback.email - skip rows tied to an admin user; always scrub the rest.
    feedback_qs = SpeciesFeedback.objects.exclude(email='').exclude(
        email__startswith=PREFIX
    ).exclude(user__in=admin_users)
    print(f'dirtyDeed scrub: {feedback_qs.count()} SpeciesFeedback record(s) to scrub.')
    for fb in feedback_qs:
        old_email = fb.email
        fb.email = scrub_email(fb.email, max_len=254)
        print(f'dirtyDeed scrub SpeciesFeedback: {old_email} -> {fb.email}')
        if modify_db:
            fb.save()

    # AquaristClub liaison contact is club-level, no User link - always scrub when set.
    clubs = AquaristClub.objects.exclude(
        Q(cares_liason_email__isnull=True) | Q(cares_liason_email='')
    ).exclude(cares_liason_email__startswith=PREFIX)
    print(f'dirtyDeed scrub: {clubs.count()} AquaristClub liaison contact(s) to scrub.')
    for club in clubs:
        old_email = club.cares_liason_email
        if club.cares_liaison_name:
            club.cares_liaison_name = PREFIX + club.cares_liaison_name
        club.cares_liason_email = scrub_email(club.cares_liason_email)
        print(f'dirtyDeed scrub AquaristClub liaison: {old_email} -> {club.cares_liason_email}')
        if modify_db:
            club.save()

    # AquaristClubEmailAlias.alias_email is tied to a User - skip if that user is an admin.
    alias_qs = AquaristClubEmailAlias.objects.exclude(
        alias_email__startswith=PREFIX
    ).exclude(user__in=admin_users)
    print(f'dirtyDeed scrub: {alias_qs.count()} AquaristClubEmailAlias record(s) to scrub.')
    for alias in alias_qs:
        old_email = alias.alias_email
        alias.alias_email = scrub_email(alias.alias_email, max_len=254)
        print(f'dirtyDeed scrub AquaristClubEmailAlias: {old_email} -> {alias.alias_email}')
        if modify_db:
            alias.save()

    if modify_db:
        print('dirtyDeed scrub: DB changes committed.')
    else:
        print('dirtyDeed scrub: DRY RUN ONLY - nothing written. Set modify_db=True to commit.')


def dirtyDeed(request):
    """
    One-off admin utility for database maintenance tasks
    WARNING: This is for temporary code execution - use with caution! 
    """
    cur_user = request.user
    userCanEdit = False
    
    if cur_user.is_staff:
        userCanEdit = True
    
    if not userCanEdit:
        raise PermissionDenied()
    
    # Dirty deed goes here ...  then return to tools2
    #print ('Dirty Deed: Nothing to do!')
    # cur_registrations = CaresRegistration.objects.all()
    # for reg in cur_registrations:
    #     if (reg.external_id):
    #         print ('Registration external id is: ' + str(reg.external_id))
    #         reg.external_id = None
    #         reg.save()

    ### TEMP: heal_bap_years - remove after one-time run ###
    #call_command('heal_bap_years')

    #dirtyDeedMigrateCaresClassifications()
    #dirtyDeedCleanBogusAssessmentDates()

    # ### Registration dev-only migration work in progress ###
    # modify_db = False
    # dirtyDeedMigrateWorkingRegistrations (modify_db)

    ### DB NULL - Empty String Cleanup ###
    #modify_db = True
    # modify_db = False
    # db_null_text_integrity_cleanup(modify_db)

    ### Initialize CARES Properties ###
    #initialize_cares_species_fields()

    ### Scrub non-admin users/emails for test-env DB prep ###
    # modify_db = True
    # dirtyDeedScrubNonAdminUsersForTesting(modify_db)

    logger.info('Admin user %s executed dirtyDeed', request.user.username)
    return render(request, 'species/tools2.html')
