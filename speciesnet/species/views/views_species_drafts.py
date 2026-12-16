"""
Species Edit Drafts (Site 2) - reviewer queue and draft review page.
See "Species Edit Drafts — Requirements.md" and species_draft_service.
"""
from datetime import datetime

from .base import *
from django.core.files.uploadedfile import UploadedFile
from django.core.paginator import Paginator
from django.http import Http404
from species.models import SpeciesFeedback, SpeciesImportStaging
from species.services import species_draft_service as drafts
from species.views.views_species_import import _redline_html
from species.views.views_feedback import open_species_feedback

Review = SpeciesImportStaging.ReviewStatus


def _require_draft_reviewer(request):
    if getattr(settings, 'SITE_ID', 1) != 2:
        raise Http404()
    if not user_can_review_species_drafts(request.user):
        raise PermissionDenied()


def _last_saved(draft):
    entries = (draft.changed_fields or {}).get('_saved_by') or []
    return datetime.fromisoformat(entries[-1]['saved_at']) if entries else draft.created


@login_required(login_url='login')
def speciesDrafts(request):
    """R-1: drafts from Site 2 Species Admins, pending oldest first."""
    _require_draft_reviewer(request)
    status = request.GET.get('status', Review.PENDING)
    family = request.GET.get('family', '')
    author = request.GET.get('author', '')

    queryset = drafts.draft_rows().select_related('import_archive__aquarist', 'existing_species', 'reviewed_by')
    if status != 'ALL':
        queryset = queryset.filter(review_status=status)
    if family:
        queryset = queryset.filter(new_cares_family=family)
    if author:
        queryset = queryset.filter(import_archive__aquarist_id=author)
    queryset = queryset.order_by('created' if status == Review.PENDING else '-created')

    page = Paginator(queryset, 100).get_page(request.GET.get('page'))
    rows = [{
        'draft': draft,
        'title': draft.existing_species.name if draft.existing_species else draft.new_name,
        'is_new': draft.action == SpeciesImportStaging.ImportAction.NEW,
        'family': drafts.display_value('cares_family', draft.new_cares_family),
        'author': draft.import_archive.aquarist,
        'last_saved': _last_saved(draft),
    } for draft in page]

    authors = User.objects.filter(aquarist_imports__name=drafts.DRAFT_ARCHIVE_NAME).distinct().order_by('username')
    context = {
        'rows': rows,
        'page_obj': page,
        'status': status,
        'family': family,
        'author': author,
        'status_choices': [(Review.PENDING, 'Pending'), (Review.APPROVED, 'Approved'), (Review.REJECTED, 'Rejected'), ('ALL', 'All')],
        'family_choices': Species.CaresFamily.choices,
        'authors': authors,
    }
    return render(request, 'species/tools/speciesDrafts.html', context)


@login_required(login_url='login')
def speciesDraft(request, pk):
    """R-2..R-7: compare, adjust, then approve and publish, or reject with a note."""
    _require_draft_reviewer(request)
    register_heif_opener()
    draft = get_object_or_404(drafts.draft_rows().select_related('import_archive__aquarist', 'existing_species', 'reviewed_by'), pk=pk)
    species = draft.existing_species
    is_open = draft.review_status == Review.PENDING
    form = None

    if is_open and request.method == 'POST':
        decision = request.POST.get('decision')
        note = request.POST.get('review_notes', '').strip()
        if decision == 'reject':
            if note:
                drafts.reject_draft(draft, request.user, note)
                messages.success(request, 'The draft was rejected and the editors were emailed.')
                return HttpResponseRedirect(reverse('speciesDrafts'))
            messages.error(request, 'Please add a note explaining why the draft is rejected.')
        elif decision == 'approve':
            instance = Species.objects.filter(pk=species.pk).first() if species else None
            form = CaresSpeciesForm(request.POST, request.FILES, instance=instance, form_actions=False)
            if form.is_valid():
                upload = form.cleaned_data.get('species_image')
                try:
                    published = drafts.approve_draft(draft, request.user, drafts.form_values(form.cleaned_data),
                                                     upload if isinstance(upload, UploadedFile) else None, note, request)
                except drafts.DraftError as e:
                    form.add_error(None, str(e))
                else:
                    messages.success(request, f'"{published.name}" was published and the editors were emailed.')
                    return HttpResponseRedirect(reverse('caresSpecies', args=[published.pk]))
            messages.error(request, 'Please correct the errors highlighted below.')

    if is_open and form is None:
        form = CaresSpeciesForm(instance=species, initial=drafts.form_initial(draft, species), form_actions=False)

    current = drafts.live_values(species) if species else {field: '' for field in drafts.DRAFT_FIELDS}
    proposed = drafts.proposed_values(draft)
    comparison = [{
        'label': label,
        'current': drafts.display_value(field, current[field]),
        'proposed': drafts.display_value(field, proposed[field]),
        'changed': current[field] != proposed[field],
    } for field, label in drafts.FIELD_LABELS.items() if field not in drafts.TEXT_FIELDS]
    text_diffs = [{
        'label': drafts.FIELD_LABELS[field],
        'current': current[field],
        'proposed': proposed[field],
        'changed': current[field] != proposed[field],
        'redline': _redline_html(current[field], proposed[field]) if current[field] != proposed[field] else '',
    } for field in drafts.TEXT_FIELDS]

    context = {
        'draft': draft,
        'species': species,
        'is_new': draft.action == SpeciesImportStaging.ImportAction.NEW,
        'is_open': is_open,
        'title': species.name if species else draft.new_name,
        'form': form,
        'comparison': comparison,
        'text_diffs': text_diffs,
        'draft_photo_url': drafts.draft_photo_url(draft),
        'saved_by': drafts.saved_by(draft),
        'stale_fields': drafts.stale_fields(draft) if is_open else [],
        'feedback_list': list(SpeciesFeedback.objects.filter(species=species).order_by('-created')) if species else [],
        'open_feedback': open_species_feedback(species) if species else [],
        'review_notes': request.POST.get('review_notes', '') if request.method == 'POST' else '',
    }
    return render(request, 'species/tools/speciesDraftDetail.html', context)
