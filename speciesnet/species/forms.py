from django.forms import ModelForm
from django import forms
from django.forms import formset_factory
from django.forms.formsets import formset_factory
from django.utils import timezone
from django.core.validators import MinValueValidator, validate_email
from django.db.models import Q
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, Fieldset, Row, Column, Field, Submit, HTML, Div
from crispy_forms.bootstrap import PrependedText, AppendedText, FormActions
import re
from .models import Species, SpeciesComment, SpeciesReferenceLink, SpeciesCollectionLocation, SpeciesInstance, SpeciesInstanceLogEntry, SpeciesInstanceLabel
from .models import SpeciesMaintenanceLog, SpeciesMaintenanceLogEntry, ImportArchive, SpeciesImportStaging
from .models import User, UserEmail, AquaristClub, AquaristClubMember
from .models import BapSubmission, BapGenus, BapSpecies, BapTier, SmpSubmission, CaresRegistration, CaresApprover
from .models import SpeciesFeedback
from .asn_tools.text_normalize import normalize_species_text
from .asn_tools.asn_utils import find_species_by_name
from .services import cares_duplicate_service
from django.urls import reverse
from django.utils.html import format_html
from allauth.account.forms import SignupForm, ResetPasswordForm
#from django_recaptcha.fields import ReCaptchaField
#from django_recaptcha.widgets import ReCaptchaV2Invisible


class CollectionPointSelectOrAddWidget(forms.MultiWidget):
    """
    Renders as a select of existing collection locations for a species
    plus a hidden text input revealed by JS when '-- Add new --' is chosen.
    """
    def __init__(self, attrs=None):
        widgets = [
            forms.Select(attrs={
                'class': 'form-select',
                'style': 'max-width: 400px;',
                'id': 'id_cp_select'
            }),
            forms.TextInput(attrs={
                'class': 'form-control mt-2',
                'style': 'max-width: 400px; display:none;',
                'id': 'id_cp_new_text',
                'placeholder': 'Type new collection location name...'
            }),
        ]
        super().__init__(widgets, attrs)

    def decompress(self, value):
        if value:
            return [value, '']
        return [None, '']


class CollectionPointField(forms.MultiValueField):
    """
    Combined select + optional add-new field for SpeciesCollectionLocation.
    Returns:
      - ''                -> nothing selected
      - '<pk>'            -> existing SpeciesCollectionLocation pk
      - 'NEW:<location>'  -> new name to be created by view logic
    """
    def __init__(self, species, allow_add=True, *args, **kwargs):
        self.species = species
        self.allow_add = allow_add
        choices = self._build_choices(species)
        fields = [
            forms.ChoiceField(choices=choices, required=False),
            forms.CharField(max_length=200, required=False),
        ]
        widget = CollectionPointSelectOrAddWidget()
        widget.widgets[0].choices = choices
        super().__init__(
            fields=fields,
            widget=widget,
            require_all_fields=False,
            *args,
            **kwargs
        )

    def _build_choices(self, species):
        existing = SpeciesCollectionLocation.objects.filter(
            species=species, is_verified=True
        ).order_by('name')
        choices = [('', '-- Not specified --')]
        choices += [(str(cp.pk), cp.name) for cp in existing]
        if self.allow_add:
            choices.append(('__add__', '➕ Add new collection location...'))
        return choices

    def compress(self, data_list):
        selected = data_list[0] if data_list else ''
        new_text = data_list[1].strip() if len(data_list) > 1 and data_list[1] else ''
        if selected == '__add__' and new_text:
            return f'NEW:{new_text}'
        if selected and selected != '__add__':
            return selected
        return ''
    
    def clean(self, value):
        pk = super().clean(value)
        if not pk:
            if self.required:
                raise forms.ValidationError('Please select a collection location.')
            return None
        try:
            return SpeciesCollectionLocation.objects.get(pk=int(pk), species=self.species)
        except (SpeciesCollectionLocation.DoesNotExist, ValueError, TypeError):
            raise forms.ValidationError('Invalid collection location selected.')


class SpeciesTextNormalizationMixin:
    """
    Shared clean_<field> methods for every Species ModelForm: normalizes
    quotes/whitespace (PASS1_SCOPE.md) on name/alt_name/common_name
    (name rule) and description/local_distribution (free-text rule).

    clean_name also blocks renaming into a collision with another
    species - but only on edit (self.instance.pk set). On create, a
    duplicate isn't a form error: the view redirects to the existing
    species instead (via find_species_by_name). SpeciesForm (the bulk
    CSV importer) never sets instance.pk, so this check naturally never
    fires there, preserving its own "report duplicate rows" behavior.
    """

    def clean_name(self):
        name = normalize_species_text(self.cleaned_data.get('name'))
        if self.instance and self.instance.pk:
            if Species.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
                raise forms.ValidationError(f'A species with the name "{name}" already exists.')
        return name

    def validate_unique(self):
        # Species.name has a DB-level unique constraint (migrations/
        # 0016_species_name_unique.py), so Django's ModelForm runs its own
        # automatic uniqueness check on it independently of clean_name above
        # - and that automatic check doesn't know about this mixin's
        # create-vs-edit distinction (a duplicate on create isn't a form
        # error; the view redirects instead - see clean_name's docstring).
        # clean_name is solely responsible for the uniqueness decision, so
        # exclude 'name' from Django's own check here.
        exclude = set(self._get_validation_exclusions())
        exclude.add('name')
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)

    def clean_alt_name(self):
        return normalize_species_text(self.cleaned_data.get('alt_name'))

    def clean_common_name(self):
        return normalize_species_text(self.cleaned_data.get('common_name'))

    def clean_description(self):
        return normalize_species_text(self.cleaned_data.get('description'), keep_linebreaks=True)

    def clean_local_distribution(self):
        return normalize_species_text(self.cleaned_data.get('local_distribution'), keep_linebreaks=True)


class SpeciesForm2(SpeciesTextNormalizationMixin, ModelForm):
    class Meta:
        model = Species
        fields = '__all__'
        exclude = ['render_cares', 'species_instance_count', 'iucn_red_list', 'cares_family', 'manage_collection_locations', 'created_by', 'last_edited_by']
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal species-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'    # 17% of row
        self.helper.field_class = 'col-md-10'                          # 83% of row
        
        # Add Bootstrap classes and placeholders
        self.fields['name'].widget.attrs.update({
            'placeholder': 'e.g., Aulonocara jacobfreibergi',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['alt_name'].widget.attrs.update({
            'placeholder': 'Alternative scientific name (if any)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['common_name'].widget.attrs.update({
            'placeholder': 'e.g., Butterfly Peacock',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['description'].widget.attrs.update({
            'rows': 4,
            'placeholder': 'Summary description of the species...',
            'class': 'form-control'
        })
        self.fields['photo_credit'].widget.attrs.update({
            'placeholder': 'Name of the person or organization providing the photo',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['local_distribution'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'placeholder': 'e.g., Lake Malawi, Otter Point',
            'class': 'form-control'
        })
        self.fields['category'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['global_region'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['cares_classification'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
                                
        self.helper.layout = Layout(
            Fieldset(
                '🐟 Species Declaration',
                Field('name', css_class='mb-1'),              # tight spacing between field rows
                Field('alt_name', css_class='mb-1'),
                Field('common_name', css_class='mb-1'),
                Field('category', css_class='mb-1'),
                Field('description', css_class='mb-1'),
                Field('global_region', css_class='mb-1'),
                Field('local_distribution', css_class='mb-1'),
                Field('cares_classification', css_class='mb-1'),
                Div(
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>The CARES Preservation Program encourages hobbyists to maintain at-risk species and distribute their offspring throughout the hobby. </strong><br>
                                    For more information about the CARES Preservation Program and how you can participate see the <a href="{% url 'cares_overview' %}">CARES Preservation Program Overview</a></small>
                        </div>
                    """),      
                ),     
                css_class='mb-1'
            ),
            Fieldset(
                '📸 Media',
                Div(
                    Field('species_image', css_class='mb-1'),
                    Field('photo_credit', css_class='mb-1'),                    
                    HTML("""
                        <div class="alert alert-info mb-1">
                            <small>💡 <strong>Please use your photos or photos with permission and include photo credit</strong></small>
                        </div>
                    """),                
                    css_class='media-fields-custom'
                ),
                css_class='mb-3 section-bordered'
            ),
            FormActions(
                Submit('submit', 'Save Species', css_class='btn btn-success btn-lg'),
                HTML('<a href="{% url \'speciesSearch\' %}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )

class CaresSpeciesForm(SpeciesTextNormalizationMixin, ModelForm):
    class Meta:
        model = Species
        fields = '__all__'
        exclude = ['render_cares', 'species_instance_count', 'category', 'manage_collection_locations', 'created_by', 'last_edited_by']
        
    def __init__(self, *args, submit_label='Save Species', form_actions=True, **kwargs):
        # submit_label: 'Save Draft for Review' on the Site 2 draft page; form_actions=False
        # leaves out the buttons (and the form tag) for a page that wraps the form itself.
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal species-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'    # 17% of row
        self.helper.field_class = 'col-md-10'                          # 83% of row
        
        # Add Bootstrap classes and placeholders
        self.fields['name'].widget.attrs.update({
            'placeholder': 'e.g., Aulonocara jacobfreibergi',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['alt_name'].widget.attrs.update({
            'placeholder': 'Alternative scientific name (if any)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['common_name'].widget.attrs.update({
            'placeholder': 'e.g., Butterfly Peacock',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['description'].widget.attrs.update({
            'rows': 4,
            'placeholder': 'Summary description of the species...',
            'class': 'form-control'
        })
        self.fields['photo_credit'].widget.attrs.update({
            'placeholder': 'Name of the person or organization providing the photo',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['local_distribution'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'placeholder': 'e.g., Lake Malawi, Otter Point',
            'class': 'form-control'
        })
        self.fields['global_region'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['cares_family'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['iucn_red_list'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })        
        self.fields['cares_classification'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['cares_assessment_date'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;',
            'type': 'date'
        })
        self.fields['iucn_assessment_date'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;',
            'type': 'date'
        })        
                                
        self.helper.layout = Layout(
            Fieldset(
                '🐟 Species Declaration',
                Field('name', css_class='mb-1'),              # tight spacing between field rows
                Field('alt_name', css_class='mb-1'),
                Field('common_name', css_class='mb-1'),
                Field('description', css_class='mb-1'),
                Field('global_region', css_class='mb-1'),
                Field('local_distribution', css_class='mb-1'),
                Field('cares_family', css_class='mb-1'),
                Field('cares_classification', css_class='mb-1'),
                Field('cares_assessment_date', css_class='mb-1'),                            
                Field('iucn_red_list', css_class='mb-1'),    
                Field('iucn_assessment_date', css_class='mb-1'),
                Div(
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>The CARES Preservation Program encourages hobbyists to maintain at-risk species and distribute their offspring throughout the hobby. </strong><br>
                                    For more information about the CARES Preservation Program and how you can participate see the <a href="{% url 'cares_overview' %}">CARES Preservation Program Overview</a></small>
                        </div>
                    """),      
                ),     
                css_class='mb-1'
            ),
            Fieldset(
                '📸 Media',
                Div(
                    Field('species_image', css_class='mb-1'),
                    Field('photo_credit', css_class='mb-1'),                    
                    HTML("""
                        <div class="alert alert-info mb-1">
                            <small>💡 <strong>Please use your photos or photos with permission and include photo credit</strong></small>
                        </div>
                    """),                
                    css_class='media-fields-custom'
                ),
                css_class='mb-3 section-bordered'
            ),
            FormActions(
                Submit('submit', submit_label, css_class='btn btn-success btn-lg'),
                HTML('<a href="{% url \'speciesSearch\' %}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )
        if not form_actions:
            self.helper.layout.fields.pop()
            self.helper.form_tag = False

class CaresSpeciesForm2(SpeciesTextNormalizationMixin, ModelForm):
    class Meta:
        model = Species
        fields = '__all__'
        exclude = ['render_cares', 'species_instance_count', 'manage_collection_locations', 'created_by', 'last_edited_by']
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal species-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'    # 17% of row
        self.helper.field_class = 'col-md-10'                          # 83% of row
        
        # Add Bootstrap classes and placeholders
        self.fields['name'].widget.attrs.update({
            'placeholder': 'e.g., Aulonocara jacobfreibergi',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['alt_name'].widget.attrs.update({
            'placeholder': 'Alternative scientific name (if any)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['common_name'].widget.attrs.update({
            'placeholder': 'e.g., Butterfly Peacock',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['description'].widget.attrs.update({
            'rows': 2,
            'placeholder': 'Summary description of the species...',
            'class': 'form-control'
        })
        self.fields['photo_credit'].widget.attrs.update({
            'placeholder': 'Name of the person or organization providing the photo',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['local_distribution'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'placeholder': 'e.g., Lake Malawi, Otter Point',
            'class': 'form-control'
        })
        self.fields['global_region'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['cares_family'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['category'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['iucn_red_list'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })        
        self.fields['cares_classification'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;'
        })
        self.fields['cares_assessment_date'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;',
            'type': 'date'
        })
        self.fields['iucn_assessment_date'].widget.attrs.update({
            'class': 'form-control',
            'style': 'max-width: 500px;',
            'type': 'date'
        })        
        self.helper.layout = Layout(

            Fieldset(
                '🐟 Species Declaration',
                Field('name', css_class='mb-1'),
                Field('alt_name', css_class='mb-1'),
                Field('common_name', css_class='mb-1'),
                Field('description', css_class='mb-1'),
                Field('global_region', css_class='mb-1'),
                Field('local_distribution', css_class='mb-1'),
                Field('category', css_class='mb-1'),                
                Field('cares_family', css_class='mb-1'),
                Field('cares_classification', css_class='mb-1'),
                Field('cares_assessment_date', css_class='mb-1'),                            
                Field('iucn_red_list', css_class='mb-1'),    
                Field('iucn_assessment_date', css_class='mb-1'),
                Div(
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>The CARES Preservation Program encourages hobbyists to maintain at-risk species and distribute their offspring throughout the hobby. </strong><br>
                                    For more information about the CARES Preservation Program and how you can participate see the <a href="{% url 'cares_overview' %}">CARES Preservation Program Overview</a></small>
                        </div>
                    """),      
                ),
                Fieldset(
                    '📍 Collection Locations',
                    Field('manage_collection_locations', css_class='mb-1'),
                    Div(
                        HTML("""
                            <div class="alert alert-info mb-2">
                                <small>💡 When checked, collection location dropdowns (sourced from the <i>Collection Locations</i> list) will be offered on CARES registration and species instance forms for this species.</small>
                            </div>
                        """),
                    ),
                    css_class='mb-1 section-bordered'
                ),
                css_class='mb-1'
            ),
            Fieldset(
                '📸 Media',
                Div(
                    Field('species_image', css_class='mb-1'),
                    Field('photo_credit', css_class='mb-1'),                    
                    HTML("""
                        <div class="alert alert-info mb-1">
                            <small>💡 <strong>Please use your photos or photos with permission and include photo credit</strong></small>
                        </div>
                    """),                
                    css_class='media-fields-custom'
                ),
                css_class='mb-3 section-bordered'
            ),
            FormActions(
                Submit('submit', 'Save Species', css_class='btn btn-success btn-lg'),
                HTML('<a href="{% url \'speciesSearch\' %}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )        

class CaresRegistrationAnonymousForm (ModelForm):
    class Meta:
        model = CaresRegistration
        fields = '__all__'
        exclude = ['name', 'species', 'aquarist', 'affiliate_club', 'offspring_shared', 'status', 
                   'last_updated_by', 'last_report_date', 'cares_approver', 'approver_notes', 'collection_location']
        widgets = { 'species_source': forms.Textarea(attrs={'rows':3,'cols':50}),
                    'species_source': forms.Textarea(attrs={'rows':1,'cols':50}),}


class CaresRegistrationAnonymousForm2(ModelForm):
    # verification_photo is blank=True on the model (to allow legacy imports with no
    # original photo) — new submissions must still require it, so re-assert it here.
    verification_photo = forms.ImageField(required=True)

    class Meta:
        model = CaresRegistration
        fields = ['aquarist_name', 'aquarist_email', 'affiliate_club', 'collection_location',
                'species_source', 'year_acquired', 'verification_photo', 'species_has_spawned']
        exclude = ['name', 'species', 'aquarist', 'offspring_shared', 'status',
                   'last_updated_by', 'last_report_date', 'cares_approver', 'approver_notes']
        widgets = {
            'species_source': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        self.species = kwargs.pop('species', None)
        held_photo = kwargs.pop('held_photo', None)
        super().__init__(*args, **kwargs)

        manage_cl = bool(self.species and getattr(self.species, 'manage_collection_locations', False))
        self._held_photo_slot = Div(css_class='mb-1')     # filled by hold_photo()

        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal registration-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold text-dark'
        self.helper.field_class = 'col-md-10'

        self.fields['aquarist_name'].widget.attrs.update({
            'placeholder': 'Your full name',
            'style': 'max-width: 300px;',
            'class': 'form-control'
        })
        self.fields['aquarist_email'].widget.attrs.update({
            'placeholder': 'Your email address',
            'style': 'max-width: 300px;',
            'class': 'form-control'
        })
        self.fields['affiliate_club'].help_text = "CARES affiliate club, if you are a member, otherwise choose 'None'"
        self.fields['affiliate_club'].widget.attrs.update({
            'style': 'max-width: 300px;',
            'class': 'form-control'
        })
        self.fields['species_source'].widget.attrs.update({
            'placeholder': 'Describe where you obtained your fish ...',
            'style': 'max-width: 600px;',
            'class': 'form-control'
        })
        self.fields['year_acquired'].help_text = 'The year you obtained your fish.'
        self.fields['year_acquired'].widget.attrs.update({
            'style': 'max-width: 300px;',
            'class': 'form-control'
        })
        self.fields['verification_photo'].help_text = 'A photo of the fish you are registering.'
        self.fields['verification_photo'].widget.attrs.update({
            'style': 'max-width: 600px;',
            'class': 'form-control'
        })
        self.fields['species_has_spawned'].help_text = 'Have your fish spawned?'
        self.fields['species_has_spawned'].widget.attrs.update({
            'style': 'max-width: 300px;',
            'class': 'form-control'
        })
        self.fields['collection_location'].help_text = 'The original wild collection location of the species, if known.'
        self.fields['collection_location'].widget.attrs.update({
            'placeholder': 'e.g. Mwanza Gulf Lake Tanganyika, Teuchitlan Springs Mexico',
            'style': 'max-width: 600px;',
            'class': 'form-control'
        })        

        # collection_location: inject as FK dropdown if species manages locations, otherwise remove
        if manage_cl:
            self.fields['collection_location'] = CollectionPointField(
                species=self.species,
                allow_add=False,
                label='Collection Location',
                required=True,
                help_text='Required — select the original wild collection location for this species.',
            )
            collection_location_field = Field('collection_location', css_class='mb-1')
        else:
            del self.fields['collection_location']
            collection_location_field = None

        self.helper.layout = Layout(
            Fieldset(
                '🐟 Registration Details',
                Field('aquarist_name', css_class='mb-1'),
                Field('aquarist_email', css_class='mb-1'),
                Field('affiliate_club', css_class='mb-1'),
                *(([collection_location_field]) if collection_location_field else []),
                Field('species_source', css_class='mb-1'),
                Field('year_acquired', css_class='mb-1'),
                Field('verification_photo', css_class='mb-1'),
                self._held_photo_slot,
                Div(
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>Photos should be reasonably clear and show the fish from a side view to enable species verification.
                            Fish should be mature enough to identify with their unique markings and colors.</strong></small>
                        </div>
                    """),
                ),
                Field('species_has_spawned', css_class='mb-1'),
                css_class='mb-1'
            ),
            FormActions(
                Submit('submit', 'Submit Registration', css_class='btn btn-success btn-lg'),
                HTML('<a href="{% url \'home\' %}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )

        # duplicate check (cares_duplicate_service): set by clean(); the confirm box stays once it has been shown
        self.duplicate_verdict = None
        self.additional_registration_confirmed = False
        if self.data.get('duplicate_prompted'):
            self._add_duplicate_confirm()
        if held_photo:
            self.hold_photo(held_photo)

    def hold_photo(self, photo_url):
        """Show the photo already uploaded (and kept by the view) so the form can be resubmitted without it."""
        self.fields['verification_photo'].required = False
        self._held_photo_slot.fields = [HTML(format_html(
            '<input type="hidden" name="held_photo" value="1">'
            '<div class="col-md-10 offset-md-2 mb-2"><img src="{}" alt="Your photo" style="max-height: 120px;" class="me-2 border">'
            '<small>Your photo is saved. Choose a new file above only if you want to replace it.</small></div>',
            photo_url))]

    def _add_duplicate_confirm(self):
        if 'confirm_additional' in self.fields:
            return
        self.fields['confirm_additional'] = forms.BooleanField(
            required=False,
            label='Yes, submit another registration',
            help_text='For example, a different strain of this species.',
        )
        self.helper.layout.fields.insert(1, Div(
            HTML('<input type="hidden" name="duplicate_prompted" value="1">'),
            HTML("""
                <div class="alert alert-warning mb-2">
                    <strong>You already have an active registration for this species.</strong>
                    Did you mean to submit another one? If so, tick the box below and submit again.
                </div>
            """),
            Field('confirm_additional', css_class='mb-1'),
            css_class='mb-2'
        ))

    def clean(self):
        cleaned_data = super().clean()
        if self._errors:
            return cleaned_data     # only check an otherwise complete submission
        verdict, existing = cares_duplicate_service.check_new_registration(self.species, cleaned_data)
        self.duplicate_verdict = verdict
        received = existing.date_requested.strftime('%b %d, %Y') if existing else ''
        if verdict == cares_duplicate_service.EXACT:
            raise forms.ValidationError(format_html(
                'This registration was already received on {} (status: {}), so there is no need to submit it again. '
                'You can check your registrations on the <a href="{}">Registration Lookup</a> page.',
                received, existing.get_status_display(), reverse('registrationLookup')))
        if verdict == cares_duplicate_service.ASK:
            if cleaned_data.get('confirm_additional'):
                self.additional_registration_confirmed = True
            else:
                self._add_duplicate_confirm()
                self.add_error('confirm_additional', f'Your earlier registration was received on {received} '
                                                     f'(status: {existing.get_status_display()}).')
        return cleaned_data


# ASN SpeciesInstance easy CARES Reg form
class CaresRegistrationFromInstanceForm(ModelForm):
    """
    ASN Site1: Register a CARES species from an existing SpeciesInstance.
    Name, email, species, has_spawned, and year_acquired
    are all sourced directly from the SpeciesInstance/User in the view —
    the aquarist only needs to supply affiliate_club, species_source,
    and a verification_photo.
    """
    # verification_photo is blank=True on the model (to allow legacy imports with no
    # original photo) — new submissions must still require it, so re-assert it here.
    verification_photo = forms.ImageField(required=True)

    class Meta:
        model = CaresRegistration
        fields = ['affiliate_club', 'species_source', 'verification_photo']
        widgets = {
            'species_source': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, species_instance=None, **kwargs):
        super().__init__(*args, **kwargs)

        if species_instance and not self.instance.pk:
            try:
                default_club = AquaristClub.objects.get(name='None')
                self.fields['affiliate_club'].initial = default_club.pk
            except AquaristClub.DoesNotExist:
                pass

        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal registration-form'
        self.helper.label_class = 'col-md-3 col-form-label fw-bold'
        self.helper.field_class = 'col-md-9'

        self.fields['affiliate_club'].help_text = "CARES affiliate club if you are a member, otherwise leave blank or choose 'None'"
        self.fields['affiliate_club'].widget.attrs.update({
            'style': 'max-width: 350px;',
            'class': 'form-control'
        })
        self.fields['species_source'].widget.attrs.update({
            'placeholder': 'Describe where you obtained your fish ...',
            'style': 'max-width: 600px;',
            'class': 'form-control'
        })
        self.fields['verification_photo'].help_text = 'Upload a photo of your fish for CARES verification (required).'
        self.fields['verification_photo'].widget.attrs.update({
            'style': 'max-width: 600px;',
            'class': 'form-control'
        })

        self.helper.layout = Layout(
            Fieldset(
                '🐟 CARES Registration Details',
                Field('affiliate_club', css_class='mb-1'),
                Field('species_source', css_class='mb-2'),
                Field('verification_photo', css_class='mb-1'),
                Div(
                    HTML("""
                        <div class="alert alert-info mb-2">
                            <small>💡 <strong>Please upload a clear photo of your fish for CARES verification purposes.</strong></small>
                        </div>
                    """),
                ),
                css_class='mb-1'
            ),
            FormActions(
                Submit('submit', 'Submit CARES Registration', css_class='btn btn-success btn-lg'),
                HTML('<a href="{{ cancel_url }}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )

# admin-only full access to normally hidden properties
class CaresRegistrationAdminForm (ModelForm):
    class Meta:
        model = CaresRegistration
        fields = '__all__'
        # last_updated_by is set by the view; as a form field it was required (null=True, no blank=True),
        # which blocked saving synced/imported registrations that have none.
        exclude = ['name', 'species', 'collection_location', 'last_updated_by']
        widgets = { 'species_source': forms.Textarea(attrs={'rows':1,'cols':50}),
                    'species_source': forms.Textarea(attrs={'rows':1,'cols':50}),
                    'approver_notes': forms.Textarea(attrs={'rows':1,'cols':50}),}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        species = self.instance.species if self.instance else None
        if species:
            # Manual edit, unlike the automatic approver swap: a CaresApprover
            # with specialty 'UDF' (Undefined) is kept as an option here on
            # purpose, since an admin occasionally needs to assign a
            # catch-all approver by hand.
            self.fields['cares_approver'].queryset = CaresApprover.objects.filter(
                Q(specialty=species.cares_family) | Q(specialty='UDF')
            )

        # The template supplies the <form> tag (multipart, for verification_photo),
        # so crispy renders only the fields plus the Save button.
        self.helper = FormHelper()
        self.helper.form_tag = False
        self.helper.add_input(Submit('submit', 'Save Changes', css_class='btn btn-success'))

# registration submition by Cares Admin
class CaresRegistrationSubmitionAdminForm (ModelForm):
    # verification_photo is blank=True on the model (to allow legacy imports with no
    # original photo) — new submissions must still require it, so re-assert it here.
    verification_photo = forms.ImageField(required=True)

    class Meta:
        model = CaresRegistration
        fields = '__all__'
        exclude = ['name', 'aquarist', 'species', 'species_has_spawned', 'offspring_shared', 
                   'status', 'cares_approver', 'approver_notes', 'last_updated_by', 'last_report_date', 'collection_location']
        widgets = { 'species_source':      forms.Textarea(attrs={'rows':1,'cols':50}),
                    }
        
# registration review by approver - general workflow edit
# class CaresRegistrationApprovalForm(ModelForm):
#     class Meta:
#         model = CaresRegistration
#         fields = ['cares_approver', 'affiliate_club', 'approver_notes', 'status']
#         widgets = {'approver_notes': forms.Textarea(attrs={'rows': 3, 'cols': 50})}


class CaresRegistrationApprovalForm(ModelForm):
    class Meta:
        model = CaresRegistration
        fields = ['cares_approver', 'affiliate_club', 'approver_notes', 'status']
        exclude = ['collection_location']
        widgets = {'approver_notes': forms.Textarea(attrs={'rows': 3, 'cols': 50})}

    def __init__(self, *args, species=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['cares_approver'].required = False

        if species:
            # Manual edit, unlike the automatic approver swap: a CaresApprover
            # with specialty 'UDF' (Undefined) is kept as an option here on
            # purpose, since an admin occasionally needs to assign a
            # catch-all approver by hand.
            self.fields['cares_approver'].queryset = CaresApprover.objects.filter(
                Q(specialty=species.cares_family) | Q(specialty='UDF')
            )

        if species and species.manage_collection_locations:
            location_choices = [('', '-- Not specified --')]
            location_choices += [
                (str(loc.pk), loc.name)
                for loc in SpeciesCollectionLocation.objects.filter(
                    species=species, is_verified=True
                ).order_by('name')
            ]

            # If the current registration has an unverified location set, include it marked as 'unverified'
            current_location = self.instance.collection_location if self.instance else None
            if current_location and not current_location.is_verified:
                nbsp = '\u00a0'
                unverified_choice = (str(current_location.pk), f'⚠{nbsp}{nbsp}{current_location.name}{nbsp}{nbsp}(unverified location)')                
                if unverified_choice[0] not in [c[0] for c in location_choices]:
                    location_choices.insert(1, unverified_choice) 

            self.fields['collection_location'] = forms.ChoiceField(
                choices=location_choices,
                required=False,
                label='Collection Location',
                help_text='Wild collection location for this species.',
                widget=forms.Select(attrs={
                    'class': 'form-select',
                    'style': 'max-width: 400px;'
                })
            )
            # Pre-select current value
            if self.instance and self.instance.collection_location_id:
                self.fields['collection_location'].initial = str(self.instance.collection_location_id)
            collection_location_field = Field('collection_location', css_class='mb-2')
        else:
            collection_location_field = None

        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.layout = Layout(
            Field('cares_approver', css_class='mb-2'),
            Field('affiliate_club', css_class='mb-2'),
            *(([collection_location_field]) if collection_location_field else []),
            Field('status', css_class='mb-2'),
            Field('approver_notes', css_class='mb-2'),    
            FormActions(
                Submit('submit', 'Save Changes', css_class='btn btn-success'),
                HTML('<a href="{% url \'caresRegistration\' form.instance.pk %}" class="btn btn-secondary ms-2">Cancel</a>'),
            )        
        )


class CaresApproverForm (ModelForm):
    class Meta:
        model = CaresApprover
        fields = '__all__'
        exclude = ['name', 'last_updated_by']
        
class SpeciesForm (SpeciesTextNormalizationMixin, ModelForm):
    class Meta:
        model = Species
        fields = '__all__'
        exclude = ['render_cares', 'species_instance_count', 'manage_collection_locations']
        widgets = {'name':                forms.Textarea(attrs={'rows':1,'cols':50}),
                    'alt_name':           forms.Textarea(attrs={'rows':1,'cols':50}),
                    'common_name':        forms.Textarea(attrs={'rows':1,'cols':50}),
                    'description':        forms.Textarea(attrs={'rows':6,'cols':50}),
                    'photo_credit':       forms.Textarea(attrs={'rows':1,'cols':50}),
                    'local_distribution': forms.Textarea(attrs={'rows':1,'cols':50}),}

    # The mixin's clean_name only rejects duplicates when self.instance.pk
    # is set. import_csv_species (the bulk CSV importer that uses this
    # form) always constructs this form with no instance=, so that never
    # fires - is_valid() still passes for a dupe row, and the importer's
    # own find_species_by_name check reports "species exists" itself.

class SpeciesImportMinimumForm (ModelForm):
    class Meta:
        model = Species
        fields = '__all__'
        exclude = ['render_cares', 'species_instance_count']
        widgets = {'name':                forms.Textarea(attrs={'rows':1,'cols':50}),
                    'alt_name':           forms.Textarea(attrs={'rows':1,'cols':50}),
                    'common_name':        forms.Textarea(attrs={'rows':1,'cols':50}),                   
                    'description':        forms.Textarea(attrs={'rows':6,'cols':50}),
                    'photo_credit':       forms.Textarea(attrs={'rows':1,'cols':50}),
                    'local_distribution': forms.Textarea(attrs={'rows':1,'cols':50}),}
        
class SpeciesInstanceForm (ModelForm):
    class Meta:
        model = SpeciesInstance
        fields = '__all__'
        exclude = ['user', 'species', 'cares_registered']
        widgets = {'name':                       forms.Textarea(attrs={'rows':1,'cols':50}),
                   'unique_traits':              forms.Textarea(attrs={'rows':1,'cols':50}),
                   'aquarist_species_video_url': forms.Textarea(attrs={'rows':1,'cols':50}),
                   'collection_point':           forms.Textarea(attrs={'rows':1,'cols':50}),
                   'aquarist_notes':             forms.Textarea(attrs={'rows':6,'cols':50}),
                   'spawning_notes':             forms.Textarea(attrs={'rows':6,'cols':50}),
                   'fry_rearing_notes':          forms.Textarea(attrs={'rows':6,'cols':50}),}

    def clean_name(self):
        return normalize_species_text(self.cleaned_data.get('name'))

class SpeciesInstanceForm2(ModelForm):
    class Meta:
        model = SpeciesInstance
        fields = '__all__'
        exclude = ['user', 'species', 'young_available_image']
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal species-instance-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'
        self.helper.field_class = 'col-md-10'
        
        # Customize field widgets
        self.fields['name'].widget.attrs.update({
            'placeholder': 'standard or extended species name',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['unique_traits'].widget.attrs.update({
            'placeholder': 'e.g. special coloration, albino, long finned, etc.',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['genetic_traits'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['year_acquired'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })                
        self.fields['collection_point'].widget.attrs.update({
            'placeholder': 'specific collection location - if known',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['aquarist_notes'].widget.attrs.update({
            'placeholder': 'Describe where you acquired the fish ... and optionally water and tank conditions, etc.',
            'class': 'form-control'
        })             
        self.fields['aquarist_species_video_url'].widget.attrs.update({
            'placeholder': 'YouTube video URL for your fish',
            'class': 'form-control'
        })
        
        # Add IDs to checkboxes for JavaScript targeting
        self.fields['have_spawned'].widget.attrs.update({'id': 'id_have_spawned'})
        self.fields['have_reared_fry'].widget.attrs.update({'id': 'id_have_reared_fry'})
        self.fields['young_available'].widget.attrs.update({'id': 'id_young_available'})
        
        self.helper.layout = Layout(
            # General Info - no border, just background
            Fieldset(
                '🐟 General Info',
                Field('name', css_class='mb-1'),
                Field('collection_point', css_class='mb-1'),
                Field('unique_traits', css_class='mb-1'),
                Field('genetic_traits', css_class='mb-1'),
                Field('year_acquired', css_class='mb-1'),
                Field('aquarist_notes', rows=3, css_class='mb-1'),
                Field('currently_keep', css_class='mb-1'),
                css_class='mb-3'
            ),          
            Fieldset(
                '📷 Media',
                Div(
                    Field('aquarist_species_image', css_class='mb-1'),
                    Field('aquarist_species_video_url', css_class='mb-1'),
                    css_class='media-fields-custom'  # Add custom class
                ),             
                css_class='mb-3 section-bordered'
            ),
            Fieldset(
                '🐟🐟🐟 Breeding',
                Row(
                    Column(
                        Field('have_spawned', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('have_reared_fry', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('young_available', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),                
                    css_class='form-row'
                ),
                # Conditional: Show only if have_spawned is checked
                Div(
                    Field('spawning_notes', rows=4, css_class='mb-1', 
                          placeholder='Describe spawning behavior, tank setup, feeding, etc.'),
                    css_class='spawning-details-section',
                    css_id='spawning_details'
                ),
                # Conditional: Show only if have_reared_fry is checked
                Div(
                    Field('fry_rearing_notes', rows=4, css_class='mb-1',
                          placeholder='Describe feeding and water change patterns, growth rates, survival rates, etc.'),
                    css_class='fry-rearing-section',
                    css_id='fry_rearing_details'
                ),               
                Div(
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 To display <strong>Spawning Notes</strong> and <strong>Fry Rearing Notes</strong> please check the corresponding checkboxes shown above.</small>
                        </div>
                    """),   
                    css_class='young-available-section',
                    css_id='young_available_details'
                ),
                css_class='mb-3 section-bordered'
            ),
            
            # Species Log - with border
            Fieldset(
                '📝 Species Log',
                Row(
                    Column(
                        Field('enable_species_log', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('log_is_private', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),               
                    css_class='form-row'
                ),
                Div(
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>Species Logs</strong> provide an additional linked page where you can add log entries including notes, photos, and vidoes.</small>
                        </div>
                    """),   
                    css_class='young-available-section',
                    css_id='young_available_details'
                ),                
                css_class='mb-3 section-bordered'
            ),
            
            # Submit Buttons
            FormActions(
                Submit('submit', 'Save Aquarist Species', css_class='btn btn-primary btn-lg'),
                HTML('<a href="{{ request.META.HTTP_REFERER }}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )

    def clean_name(self):
        return normalize_species_text(self.cleaned_data.get('name'))

class CombinedSpeciesForm(forms.Form):
    # Species fields
    species_name = forms.CharField(
        max_length=240,
        label='Species Name',
        help_text='<i>Scientific name of the species - please confirm spelling</i>'
    )
    species_description = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 3}),
        required=False,
        label='Species Description',
        help_text='<i>Please add 1-2 sentences describing the species</i>'        
    )
    category = forms. ChoiceField(
        choices=Species.Category.choices,
        initial=Species.Category. CICHLIDS,
        label='Category'
    )
    global_region = forms.ChoiceField(
        choices=Species. GlobalRegion.choices,
        initial=Species.GlobalRegion. AFRICA,
        label='Global Region'
    )
    cares_classification = forms.ChoiceField(
        choices=Species.CaresStatus.choices,
        initial=Species.CaresStatus.NOT_CARES_SPECIES,
        label='CARES Classification'
    )
    
    # SpeciesInstance fields
    aquarist_notes = forms.CharField(
        widget=forms. Textarea(attrs={'rows': 3}),
        required=False,
        label='Aquarist Notes',
        help_text='<i>Describe where you acquired these fish and any notes on the tank, tank mates, water conditions, etc ...</i>'
    )
    unique_traits = forms.CharField(
        max_length=200,
        required=False,
        label='Unique Traits',
        help_text='<i><b>Optional:</b> Description of special traits of your fish. For example unique color, fins, etc.</i>'
    )
    genetic_traits = forms.ChoiceField(
        choices=SpeciesInstance.GeneticLine.choices,
        initial=SpeciesInstance.GeneticLine.AQUARIUM_STRAIN,
        label='Genetic Line'
    )
    collection_point = forms. CharField(
        max_length=200,
        required=False,
        label='Collection Point',
        help_text='<i><b>Optional:</b> Original collection location if known</i>'
    )
    year_acquired = forms.IntegerField(
        initial=lambda: timezone.now().year,
        min_value=1900,
        max_value=2100,
        required=False,
        label='Year Acquired'
    )
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper. form_method = 'post'

        self.helper.layout = Layout(
            HTML('<h3 class="mt-3 mb-1">Species Profile</h3> <p><i>Shared info used by all hobbyists keeping this species</i></p>' ),
            Div(  
                Fieldset(
                    '',
                    Row(
                        Column('species_name', css_class='col-md-12 mb-3'),
                    ),
                    Row(
                        Column('species_description', css_class='col-md-12 mb-3'),
                    ),
                    Row(
                        Column('category', css_class='col-md-4 mb-3'),
                        Column('global_region', css_class='col-md-4 mb-3'),
                        Column('cares_classification', css_class='col-md-4 mb-3'),
                    ),
                    css_class='mb-4'
                ),
                css_class='card-body px-4 py-3 section-bordered',
                style='background-color: ##b6d7ef;;'
            ),

            HTML('<h3 class="mb-3 mt-4">Aquarist Species</h3>'),
            Fieldset(
                '',
                Row(
                    Column('aquarist_notes', css_class='col-md-12 mb-3'),
                ),
                Row(
                    Column('unique_traits', css_class='col-md-6 mb-3'),
                    Column('genetic_traits', css_class='col-md-6 mb-3'),
                ),
                Row(
                    Column('collection_point', css_class='col-md-8 mb-3'),
                    Column('year_acquired', css_class='col-md-4 mb-3'),
                ),
            ),
            Submit('submit', 'Save', css_class='btn btn-primary btn-lg mt-3')
        )
    
    def clean_species_name(self):
        name = normalize_species_text(self.cleaned_data.get('species_name'))
        if find_species_by_name(name) is not None:
            raise forms.ValidationError(
                f'A species with the name "{name}" already exists.  '
                'Please use the Search Species option to find this species.'
            )
        return name

    def clean_species_description(self):
        return normalize_species_text(self.cleaned_data.get('species_description'), keep_linebreaks=True)


    def clean_year_acquired(self):
        from datetime import datetime
        year = self.cleaned_data.get('year_acquired')
        if year and year > datetime.now().year:
            raise forms.ValidationError('Year acquired cannot be in the future.')
        return year

        
class SpeciesInstanceLogEntryForm (ModelForm):
    class Meta:
        model = SpeciesInstanceLogEntry
        fields = '__all__'
        exclude = ['speciesInstance']
        widgets = {'name':                forms.Textarea(attrs={'rows':1,'cols':60}),
                   'log_entry_video_url': forms.Textarea(attrs={'rows':1,'cols':60}),
                   'log_entry_notes':     forms.Textarea(attrs={'rows':6,'cols':60}),}

class SpeciesCommentForm (ModelForm):
    class Meta:
        model = SpeciesComment
        fields = ['comment']
        exclude = ['user', 'species']
        widgets = {'comment':            forms.Textarea(attrs={'rows':1,'cols':60}),}

class SpeciesReferenceLinkForm (ModelForm):
    class Meta:
        model = SpeciesReferenceLink
        fields = '__all__'
        exclude = ['user', 'species']
        widgets = {'name':                forms.Textarea(attrs={'rows':1,'cols':96}),
                   'reference_url':       forms.Textarea(attrs={'rows':1,'cols':96}),}

class SpeciesMaintenanceLogForm (ModelForm):
    class Meta:
        model = SpeciesMaintenanceLog
        fields = '__all__'
        exclude = ['species', 'speciesInstances', 'collaborators']
        widgets = { 'name':                 forms.Textarea(attrs={'rows':1,'cols':60}),
                    'description':          forms.Textarea(attrs={'rows':2,'cols':60}),}

class SpeciesMaintenanceLogEntryForm (ModelForm):
    class Meta:
        model = SpeciesMaintenanceLogEntry
        fields = '__all__'
        exclude = ['speciesMaintenanceLog']
        widgets = { 'name':                forms.Textarea(attrs={'rows':1,'cols':60}),  
                    'log_entry_video_url': forms.Textarea(attrs={'rows':1,'cols':60}),                                
                     'log_entry_notes':    forms.Textarea(attrs={'rows':6,'cols':60}),}
            
class MaintenanceGroupCollaboratorForm (forms.Form):
    def __init__(self, *args, **kwargs):
        dynamic_choices = kwargs.pop('dynamic_choices', [])
        super().__init__(*args, **kwargs)
        self.fields['users'].choices = dynamic_choices
    users = forms.MultipleChoiceField(choices=(), widget=forms.CheckboxSelectMultiple(), required=True)

class MaintenanceGroupSpeciesForm (forms.Form):
    def __init__(self, *args, **kwargs):
        dynamic_choices = kwargs.pop('dynamic_choices', [])
        super().__init__(*args, **kwargs)
        self.fields['species'].choices = dynamic_choices
    species = forms.MultipleChoiceField(choices=(), widget=forms.CheckboxSelectMultiple(), required=True)

class SpeciesLabelsSelectionForm (forms.Form):
    def __init__(self, *args, **kwargs):
        dynamic_choices = kwargs.pop('dynamic_choices', [])
        super().__init__(*args, **kwargs)
        self.fields['species'].choices = dynamic_choices
    species = forms.MultipleChoiceField(choices=(), widget=forms.CheckboxSelectMultiple(), required=True)

class SpeciesLabelsAddTextForm (forms.Form):
    def __init__(self, *args, **kwargs):
        dynamic_choices = kwargs.pop('dynamic_choices', [])
        super().__init__(*args, **kwargs)
        self.fields['species'].choices = dynamic_choices
    species = forms.MultipleChoiceField(choices=(), widget=forms.CheckboxSelectMultiple(), required=True)

class SpeciesInstanceLabelForm(forms.ModelForm):
    #qr_code = forms.ImageField()
    name       = forms.CharField    (widget=forms.TextInput(attrs={'class': 'form-control'}), max_length=200, required=True)
    text_line1 = forms.CharField    (widget=forms.TextInput(attrs={'class': 'form-control'}), max_length=100, required=False)
    text_line2 = forms.CharField    (widget=forms.TextInput(attrs={'class': 'form-control'}), max_length=100, required=False)
    number     = forms.IntegerField (widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'style': 'width: 80px;'}), validators=[MinValueValidator(1)])
    #widget=forms.NumberInput(attrs={'style': 'width: 200px;'})

    class Meta:
        model = SpeciesInstanceLabel
        fields = ['name', 'text_line1', 'text_line2', 'number']

SpeciesInstanceLabelFormSet = formset_factory(SpeciesInstanceLabelForm, extra=0)

class SpeciesSearchFilterForm (forms.Form):
    CATEGORY_CHOICES = [
        ('CIC', 'Cichlids'),
        ('RBF', 'Rainbowfish'),
        ('KLF', 'Killifish'),
        ('CHA', 'Characins'),
        ('CAT', 'Catfish'),
        ('LVB', 'Livebearers'),
        ('CYP', 'Cyprinids'),
        ('ANA', 'Anabatids'),
        ('LCH', 'Loaches'),
        ('',    'All Categories',),
    ]
    GLOBAL_REGION_CHOICES = [
        ('AFR', 'Africa'),
        ('SAM', 'South America'),
        ('CAM', 'Central America'),
        ('NAM', 'North America'),
        ('SEA', 'Southeast Asia'),
        ('AUS', 'Oceania'),
        ('EUR', 'Europe'),
        ('',    'All Regions'),      
    ]   
    CARES_FAMILY_CHOICES = [
        ('RIC', 'Adrianichthyidae (Ricefish)'),
        ('ANA', 'Anabantidae (Climbing Gouramies)'),
        ('EKF', 'Aphaniidae (Eurasian Killifish)'),
        ('MKF', 'Bedotiidae (Madagascan Killifish)'),
        ('OKF', 'Killifish (Other Killifish)'),
        ('CHA', 'Characidae (Tetras)'),
        ('CIC', 'Cichlidae (Cichlids)'),
        ('LCH', 'Cobitidae (Loaches)'),
        ('CYP', 'Cyprinidae (Minnows and Carps)'),
        ('PUP', 'Cyprinodontidae (Pupfish)'),
        ('GOB', 'Gobiidae (Gobies)'),
        ('GOO', 'Goodeidae (Splitfins)'),
        ('LOR', 'Loricariidae (Armoured Catfish)'),
        ('RBF', 'Melanotaeniidae (Rainbowfish)'),
        ('SQU', 'Mochokidae (Squeakers)'),
        ('TCA', 'Nothobranchiidae (Toothcarps)'),
        ('LVB', 'Poeciliidae (Livebearers)'),
        ('BLE', 'Pseudomugilidae (Blue Eyes)'),
        ('RIV', 'Rivulidae (Rivulus)'),
        ('VLC', 'Valenciidae (Valencias)'),
        ('',    'All Families'),
    ]
    category = forms.ChoiceField (choices = CATEGORY_CHOICES, required = False)
    region   = forms.ChoiceField (choices = GLOBAL_REGION_CHOICES, required = False)
    cares_family = forms.ChoiceField (choices = CARES_FAMILY_CHOICES, required = False)

class BapSubmissionFilterForm (forms.Form):
    STATUS_CHOICES = [
        ('OPEN', 'Open'),
        ('APRV', 'Approved'),
        ('DECL', 'Declined'),
        ('RESU', 'Resubmitted'),
        ('CLSD', 'Closed'),
        ('DUPL', 'Duplicate'),
        ('',    'All Status Options'),
    ]
    status = forms.ChoiceField (choices = STATUS_CHOICES, required = False)

class BapSubmissionForm (ModelForm):
    spawning_notes = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 6, 'cols': 50}),
        required=False,
        label='Spawning Notes',
    )
    fry_rearing_notes = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 6, 'cols': 50}),
        required=False,
        label='Fry Rearing Notes',
    )

    class Meta:
        model = BapSubmission
        fields = '__all__'
        exclude = ['name', 'aquarist', 'club', 'points', 'year', 'bap_year', 'speciesInstance', 'species', 'status', 'active', 'notes']

    def __init__(self, *args, species_instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        if species_instance is not None:
            self.fields['spawning_notes'].initial = species_instance.spawning_notes
            self.fields['fry_rearing_notes'].initial = species_instance.fry_rearing_notes
        self.helper = FormHelper()
        self.helper.form_tag = False
        self.helper.form_method = 'post'
        self.helper.layout = Layout(
            Field('spawning_notes', css_class='mb-3'),
            Field('fry_rearing_notes', css_class='mb-3'),
            Submit('submit', 'Submit', css_class='btn btn-primary')
        )


class BapSubmissionFormEdit (ModelForm):
    spawning_notes = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 6, 'cols': 50}),
        required=False,
        label='Spawning Notes',
    )
    fry_rearing_notes = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 6, 'cols': 50}),
        required=False,
        label='Fry Rearing Notes',
    )

    class Meta:
        model = BapSubmission
        fields = '__all__'
        exclude = ['name', 'club', 'aquarist', 'speciesInstance', 'species', 'bap_year', 'status', 'year', 'points', 'admin_comments', 'active', 'notes']
        widgets = {'breeder_comments': forms.Textarea(attrs={'rows':1,'cols':50, 'class': 'form-control', 'style': 'max-width: 700px;'}),}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.speciesInstance_id:
            si = self.instance.speciesInstance
            self.fields['spawning_notes'].initial = si.spawning_notes
            self.fields['fry_rearing_notes'].initial = si.fry_rearing_notes

        self.fields['request_points_review'].label = 'Request Points Review'

        self.fields['spawning_notes'].widget.attrs.update({
            'style': 'max-width: 700px;',
            'class': 'form-control',
        })
        self.fields['fry_rearing_notes'].widget.attrs.update({
            'style': 'max-width: 700px;',
            'class': 'form-control',
        })
        self.fields['breeder_comments'].widget.attrs.update({
            'style': 'max-width: 700px;',
            'class': 'form-control',
        })

        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_tag = False
        self.helper.form_class = 'form-horizontal'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'
        self.helper.field_class = 'col-md-10'
        self.helper.layout = Layout(
            Field('spawning_notes', css_class='mb-3'),
            Field('fry_rearing_notes', css_class='mb-3'),
            Field('breeder_comments', css_class='mb-3'),
            Field('request_points_review', wrapper_class='form-check mb-3'),
        )

class BapSubmissionFormAdminEdit (ModelForm):
    spawning_notes = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 6, 'cols': 50}),
        required=False,
        label='Spawning Notes',
    )
    fry_rearing_notes = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 6, 'cols': 50}),
        required=False,
        label='Fry Rearing Notes',
    )

    class Meta:
        model = BapSubmission
        fields = '__all__'
        exclude = ['name', 'club', 'aquarist', 'speciesInstance', 'species', 'bap_year', 'active', 'notes']
        widgets = {'breeder_comments': forms.Textarea(attrs={'rows':1,'cols':50, 'class': 'form-control', 'style': 'max-width: 700px;'}),
                    'admin_comments': forms.Textarea(attrs={'rows':2,'cols':50, 'class': 'form-control', 'style': 'max-width: 700px;'}),}        

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.speciesInstance_id:
            si = self.instance.speciesInstance
            self.fields['spawning_notes'].initial = si.spawning_notes
            self.fields['fry_rearing_notes'].initial = si.fry_rearing_notes

        self.fields['status'].widget.attrs.update({
            'style': 'max-width: 200px;',
            'class': 'form-select',
        })
        self.fields['year'].widget.attrs.update({
            'style': 'max-width: 150px;',
            'class': 'form-control',
        })
        self.fields['points'].widget.attrs.update({
            'style': 'max-width: 150px;',
            'class': 'form-control',
        })
        self.fields['request_points_review'].label = 'Request Points Review'
        self.fields['spawning_notes'].widget.attrs.update({
            'style': 'max-width: 700px;',
            'class': 'form-control',
        })
        self.fields['fry_rearing_notes'].widget.attrs.update({
            'style': 'max-width: 700px;',
            'class': 'form-control',
        })
        self.fields['breeder_comments'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control',
        })
        self.fields['admin_comments'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control',
        })

        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_tag = False
        self.helper.form_class = 'form-horizontal'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'
        self.helper.field_class = 'col-md-10'
        self.helper.layout = Layout(
            Field('status', css_class='mb-3'),
            Field('year', css_class='mb-3'),
            Div(
                Div(HTML('<label class="col-form-label fw-bold">Points</label>'), css_class='col-md-2'),
                Div(
                    HTML('''
                        <div class="d-flex align-items-center flex-wrap">
                            <div style="max-width: 150px;">{{ form.points }}</div>
                            <div class="form-check ms-4 mb-0 d-flex align-items-center">
                                {{ form.request_points_review }}
                                <label class="form-check-label ms-1 mb-0" for="{{ form.request_points_review.id_for_label }}">Request Points Review</label>
                            </div>
                        </div>
                    '''),
                    css_class='col-md-10'
                ),
                css_class='row mb-3'
            ),
            Field('breeder_comments', css_class='mb-3'),
            Field('spawning_notes', css_class='mb-3'),
            Field('fry_rearing_notes', css_class='mb-3'),
            Field('admin_comments', css_class='mb-3'),
        )

class SmpSubmissionForm(ModelForm):
    class Meta:
        model = SmpSubmission
        fields = '__all__'
        exclude = ['name', 'aquarist', 'club', 'year', 'bap_year', 'speciesInstance', 'species', 'maintenance_year_number', 'base_points', 'smp_points', 'status', 'active']
        widgets = {'notes': forms.Textarea(attrs={'rows': 8, 'cols': 50})}


class SmpSubmissionFormEdit(ModelForm):
    class Meta:
        model = SmpSubmission
        fields = '__all__'
        exclude = ['name', 'club', 'aquarist', 'speciesInstance', 'species', 'bap_year', 'maintenance_year_number', 'base_points', 'smp_points', 'admin_comments', 'active']
        widgets = {
            'notes': forms.Textarea(attrs={'rows': 8, 'cols': 50}),
            'breeder_comments': forms.Textarea(attrs={'rows': 1, 'cols': 50}),
        }


class SmpSubmissionFormAdminEdit(ModelForm):
    class Meta:
        model = SmpSubmission
        fields = '__all__'
        exclude = ['name', 'club', 'aquarist', 'speciesInstance', 'species', 'bap_year', 'maintenance_year_number', 'base_points', 'smp_points', 'active']
        widgets = {
            'notes': forms.Textarea(attrs={'rows': 8, 'cols': 50}),
            'breeder_comments': forms.Textarea(attrs={'rows': 1, 'cols': 50}),
            'admin_comments': forms.Textarea(attrs={'rows': 2, 'cols': 50}),
        }

class BapGenusForm (ModelForm):
    class Meta:
        model = BapGenus
        fields = '__all__'
        exclude = ['name', 'club', 'example_species', 'species_count', 'species_override_count']

class BapSpeciesForm (ModelForm):
    class Meta:
        model = BapSpecies
        fields = '__all__'
        exclude = ['name', 'species', 'club']        


class BapTierForm(ModelForm):
    class Meta:
        model = BapTier
        fields = '__all__'
        exclude = ['club']

class AquaristClubForm (ModelForm):
    class Meta:
        model = AquaristClub
        exclude = ['next_member_number']
        widgets = {'name':               forms.Textarea(attrs={'rows':1,'cols':50}),
                   'website':            forms.Textarea(attrs={'rows':1,'cols':50}),
                   'city':               forms.Textarea(attrs={'rows':1,'cols':50}),
                   'state':              forms.Textarea(attrs={'rows':1,'cols':50}),
                   'country':            forms.Textarea(attrs={'rows':1,'cols':50}),
                   'about':              forms.Textarea(attrs={'rows':2,'cols':50}),
                   'bap_guidelines':     forms.Textarea(attrs={'rows':8,'cols':50}),}
        
class AquaristClubForm2 (ModelForm):
    # Write-only API key input — always rendered blank; never pre-populated.
    # Kept outside Meta.fields so it cannot accidentally be written via the
    # normal ModelForm save() path.
    auction_fish_api_key_input = forms.CharField(
        required=False,
        label='Auction.fish API Key',
        widget=forms.PasswordInput(
            render_value=False,
            attrs={'class': 'form-control', 'style': 'max-width: 500px;',
                   'autocomplete': 'new-password',
                   'placeholder': 'Paste new API key to update (leave blank to keep existing)'}
        ),
    )
    clear_auction_fish_api_key = forms.BooleanField(
        required=False,
        label='Clear API Key',
        help_text='Check to remove the stored API key and hint.',
    )

    class Meta:
        model = AquaristClub
        # Explicitly list fields — never use __all__ to avoid accidentally
        # including auction_fish_api_key (the encrypted raw field).
        # cares_liaison_name/cares_liason_email are Site 2 (CARES CSO)-only
        # fields, exposed on AquaristClubForm2BB instead.
        exclude = [
            'next_member_number', 'auction_fish_api_key', 'auction_fish_api_key_hint',
            'club_api_key', 'club_api_key_hint',
            'cares_liaison_name', 'cares_liason_email',
        ]
        widgets = {
            'about':              forms.Textarea(attrs={'rows': 3}),
            'bap_guidelines':     forms.Textarea(attrs={'rows': 8}),
        }
          
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal aqurist-club-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'
        self.helper.field_class = 'col-md-10'

        self.fields['name'].widget.attrs.update({
            'placeholder': 'Full name of your club',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['acronym'].widget.attrs.update({
            'placeholder': "Short all-caps acronym, e.g. 'ACA', 'AKA', 'PVAS' ... etc",
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['about'].widget.attrs.update({
            'placeholder': 'Short 1-2 sentences describing your club',
            'style': 'max-width: 750px;',
            'class': 'form-control'
        })      
        self.fields['website'].widget.attrs.update({
            'placeholder': 'Full url for your site, e.g. https://www.aka.org',
            'style': 'max-width: 750px;',
            'class': 'form-control'
        }) 
        self.fields['city'].widget.attrs.update({
            'placeholder': 'City where your club meets or is located, e.g. Boston (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['state'].widget.attrs.update({
            'placeholder': 'e.g. Massachusets or MA (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['country'].widget.attrs.update({
            'placeholder': 'e.g. USA, Canada, Norway ... (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        }) 
        self.fields['require_member_approval'].help_text = 'Admins must approve members before accessing club pages.'
        self.fields['require_member_approval'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })   
        self.fields['is_bap_club'].help_text = 'Enables BAP Features for your club.'
        self.fields['is_bap_club'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })   
        self.fields['is_cares_club'].help_text = 'Enables CARES Liaison Feature.'
        self.fields['is_cares_club'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        }) 
        self.fields['is_smp_club'].help_text = 'Enables CARES SMP submissions and leaderboard features.'
        self.fields['is_smp_club'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['bap_guidelines'].widget.attrs.update({
            'placeholder': "Short summary of your Club's BAP rules",
            'style': 'max-width: 750px;',
            'class': 'form-control'
        })
        self.fields['bap_default_points'].help_text = 'Default and most common value applied to BAP Genus entries'
        self.fields['bap_default_points'].widget.attrs.update({
            'style': 'max-width: 250px;',
            'class': 'form-control'
        }) 
        self.fields['cares_muliplier'].help_text = 'e.g. 2 doubles the points for CARES Species. Enter 1 if you do not want to use a multiplier'
        self.fields['cares_muliplier'].widget.attrs.update({
            'style': 'max-width: 250px;',
            'class': 'form-control'
        }) 
        self.fields['bap_start_date'].help_text = 'The start date for your annual BAP cycle, e.g. September 1st or January 1st.'
        self.fields['bap_start_date'].widget.attrs.update({
            'style': 'max-width: 250px;',
            'class': 'form-control'
        }) 
        self.fields['bap_end_date'].help_text = 'The end date for your annual BAP cycle, e.g. June 30th or December 31st.'
        self.fields['bap_end_date'].widget.attrs.update({
            'style': 'max-width: 250px;',
            'class': 'form-control'
        })
        self.fields['bap_invite_interval_days'].help_text = 'Minimum days before a non-member seller is re-invited to join after a BAP import.'
        self.fields['bap_invite_interval_days'].widget.attrs.update({
            'style': 'max-width: 250px;',
            'class': 'form-control'
        })
        self.fields['cares_smp_multiplier'].help_text = 'SMP points multiplier applied to base BAP points.'
        self.fields['cares_smp_multiplier'].widget.attrs.update({
            'style': 'max-width: 250px;',
            'class': 'form-control'
        })
        self.fields['cares_smp_year_cap'].help_text = 'Maximum maintenance year multiplier applied in SMP.'
        self.fields['cares_smp_year_cap'].widget.attrs.update({
            'style': 'max-width: 250px;',
            'class': 'form-control'
        })
        self.fields['require_spawning_notes'].help_text = 'Require spawning notes before BAP/SMP approval.'
        self.fields['require_fry_rearing_notes'].help_text = 'Require fry-rearing notes before BAP/SMP approval.'
        self.fields['auction_fish_slug'].widget.attrs.update({
            'placeholder': 'e.g. pioneer-valley-aquarium-society',
            'style': 'max-width: 500px;',
            'class': 'form-control',
        })
        self.helper.layout = Layout(
            # Don't want a legend/title at top just not very useful - so swap Div for FieldSet
            # Fieldset(
            Div(
                Field('name', css_class='mb-1'),
                Field('acronym', css_class='mb-1'),
                Field('logo_image', css_class='mb-1'),
                Field('website', css_class='mb-1'),
                Field('about', css_class='mb-1'),
                Field('city', css_class='mb-1'),
                Field('state', css_class='mb-1'),
                Field('country', css_class='mb-1'),
                css_class='mb-3'
            ),    
            Fieldset(
                'Club Features',  
                Row(
                    Column(
                        Field('is_bap_club', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('is_cares_club', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('is_smp_club', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('require_member_approval', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),                
                    css_class='form-row'
                ),
                Div( 
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>Checking options turns on or off Club features. </strong><br>
                                    Checking <i>BAP Club</i> enables the BAP program for your club. &nbsp;Unchecking hides all BAP features.<br>
                                    Checking <i>CARES Club</i> enables the CARES Liaison role. &nbsp;Unchecking disables CARES features.<br>
                                    Checking <i>SMP Club</i> enables CARES SMP submissions/leaderboards for eligible club members.<br>
                            </div>
                    """),      
                ),                  
                css_class='mb-3 section-bordered'
            ),

            Fieldset(
                'BAP Features',
                Field('bap_guidelines', css_class='mb-1'),
                Field('bap_default_points', css_class='mb-1'),
                Field('cares_muliplier', css_class='mb-1'),
                Field('bap_start_date', css_class='mb-1'),
                Field('bap_end_date', css_class='mb-1'),
                Field('bap_invite_interval_days', css_class='mb-1'),
                Field('cares_smp_multiplier', css_class='mb-1'),
                Field('cares_smp_year_cap', css_class='mb-1'),
                Field('require_spawning_notes', css_class='mb-1'),
                Field('require_fry_rearing_notes', css_class='mb-1'),
                css_class='mb-3 section-bordered'
            ),  

            Fieldset(
                'Auction.fish Integration',
                Field('auction_fish_slug', css_class='mb-1'),
                Field('auction_fish_api_key_input', css_class='mb-1'),
                HTML('{% if aquaristClub.has_auction_fish_api_key %}'
                     '<p class="text-success mb-1"><small>🔑 Key configured: <code>{{ aquaristClub.auction_fish_api_key_hint }}</code></small></p>'
                     '{% else %}'
                     '<p class="text-muted mb-1"><small>No key configured.</small></p>'
                     '{% endif %}'),
                Field('clear_auction_fish_api_key', css_class='mb-1'),
                css_class='mb-3 section-bordered',
            ),

            # Submit Buttons
            FormActions(
                Submit('submit', 'Save Club Configuration', css_class='btn btn-success btn-lg'),
                HTML('<a href="{{ request.META.HTTP_REFERER }}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )

    def save(self, commit=True):
        """
        Handle write-only auction.fish API key logic:
        - If 'Clear API Key' is checked, clear key and hint regardless of
          whether a new key value was also submitted (clear takes precedence).
        - Otherwise, if a non-blank key was submitted, encrypt-and-store it
          and recompute the hint.
        - If submitted key is blank and clear is unchecked, the existing key
          and hint are left completely untouched (strict no-op).
        """
        club = super().save(commit=False)
        new_key = self.cleaned_data.get('auction_fish_api_key_input', '').strip()
        do_clear = self.cleaned_data.get('clear_auction_fish_api_key', False)

        if do_clear:
            # Clearing takes precedence over any new value that may also be present.
            club.auction_fish_api_key = ''
            club.auction_fish_api_key_hint = ''
        elif new_key:
            club.auction_fish_api_key = new_key
            club.auction_fish_api_key_hint = AquaristClub._compute_api_key_hint(new_key)
        # else: blank submission + checkbox unchecked → no-op; existing key/hint unchanged.

        if commit:
            club.save()
        return club
# Bare Bones Club Creation/Edit form for CARES Site 2 usage only
class AquaristClubForm2BB (ModelForm):
    class Meta:
        model = AquaristClub
        fields = ['name', 'acronym', 'about', 'logo_image', 'website', 'city', 'state', 'country',
                  'cares_liaison_name', 'cares_liason_email']
        widgets = {
            'about': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal aqurist-club-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'
        self.helper.field_class = 'col-md-10'

        self.fields['name'].widget.attrs.update({
            'placeholder': 'Full name of your club',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['acronym'].widget.attrs.update({
            'placeholder': "Short all-caps acronym, e.g. 'ACA', 'AKA', 'PVAS' ... etc",
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['about'].widget.attrs.update({
            'placeholder': 'Short 1-2 sentences describing your club',
            'style': 'max-width: 750px;',
            'class': 'form-control'
        })      
        self.fields['website'].widget.attrs.update({
            'placeholder': 'Full url for your site, e.g. https://www.aka.org',
            'style': 'max-width: 750px;',
            'class': 'form-control'
        }) 
        self.fields['city'].widget.attrs.update({
            'placeholder': 'City where your club meets or is located, e.g. Boston (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['state'].widget.attrs.update({
            'placeholder': 'e.g. Massachusets or MA (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['country'].widget.attrs.update({
            'placeholder': 'e.g. USA, Canada, Norway ... (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['cares_liaison_name'].help_text = 'Name of the person acting as CARES Liaison for your club.'
        self.fields['cares_liaison_name'].widget.attrs.update({
            'placeholder': 'e.g. Jane Doe',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['cares_liason_email'].help_text = 'Contact email for your club\'s CARES Liaison.'
        self.fields['cares_liason_email'].widget.attrs.update({
            'placeholder': 'e.g. cares@yourclub.org',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })

        self.helper.layout = Layout(
            # Don't want a legend/title at top just not very useful - so swap Div for FieldSet
            # Fieldset(
            Div(
                Field('name', css_class='mb-1'),
                Field('acronym', css_class='mb-1'),
                Field('logo_image', css_class='mb-1'),
                Field('website', css_class='mb-1'),
                Field('about', css_class='mb-1'),
                Field('city', css_class='mb-1'),
                Field('state', css_class='mb-1'),
                Field('country', css_class='mb-1'),
                css_class='mb-3'
            ),

            Fieldset(
                'CARES Liaison',
                Field('cares_liaison_name', css_class='mb-1'),
                Field('cares_liason_email', css_class='mb-1'),
                css_class='mb-3 section-bordered'
            ),

            # Submit Buttons
            FormActions(
                Submit('submit', 'Save Club Configuration', css_class='btn btn-success btn-lg'),
                HTML('<a href="{{ request.META.HTTP_REFERER }}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )        

        
class AquaristClubMemberJoinForm (ModelForm):
    class Meta:
        model = AquaristClubMember
        fields = '__all__'
        exclude = ['name', 'club', 'membership_approved', 'is_club_admin', 'is_cares_admin', 'bap_participant']

class AquaristClubMemberForm (ModelForm):
    class Meta:
        model = AquaristClubMember
        fields = '__all__'
        exclude = ['name', 'club']

class UserProfileForm (ModelForm):
    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'state', 'country', 'is_private_name', 'is_private_email', 'is_private_location']
        widgets = { 'first_name':         forms.Textarea(attrs={'rows':1,'cols':40}),
                    'last_name':          forms.Textarea(attrs={'rows':1,'cols':40}),                   
                    'state':              forms.Textarea(attrs={'rows':1,'cols':40}),
                    'country':            forms.Textarea(attrs={'rows':1,'cols':40}),}

class UserProfileForm2(ModelForm):
    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'state', 'country', 
                  'is_private_name', 'is_private_email', 'is_private_location',
                  'prefer_tile_view',
                  'instagram_url', 'facebook_url', 'youtube_url' ]
        #exclude = ['user', 'species', 'young_available_image']
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal user-profile-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'
        self.helper.field_class = 'col-md-10'
        
        # Customize field widgets
        self.fields['first_name'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['last_name'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['state'].widget.attrs.update({
            'placeholder': 'e.g. Massachusets or MA (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['country'].widget.attrs.update({
            'placeholder': 'e.g. USA, Canada, Norway ... (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        }) 
        self.fields['instagram_url'].widget.attrs.update({
            'placeholder': 'https://instagram.com/username',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })   
        self.fields['facebook_url'].widget.attrs.update({
            'placeholder': 'https://facebook.com/username',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })   
        self.fields['youtube_url'].widget.attrs.update({
            'placeholder': 'https://youtube.com/@username',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })                                        
        
        self.fields['is_private_name'].widget.attrs.update({'id': 'id_is_private_name'})
        self.fields['is_private_email'].widget.attrs.update({'id': 'id_is_private_email'})
        self.fields['is_private_location'].widget.attrs.update({'id': 'id_is_private_location'})
        self.fields['prefer_tile_view'].widget.attrs.update({'id': 'id_prefer_tile_view'})

        self.helper.layout = Layout(
            # Don't want a legend/title at top just not very useful - so swap Div for FieldSet
            # General Info - no border, just background
            # Fieldset(
            Div(
                Field('first_name', css_class='mb-1'),
                Field('last_name', css_class='mb-1'),
                Field('state', css_class='mb-1'),
                Field('country', css_class='mb-1'),
                css_class='mb-3'
            ),    

            Fieldset(
                '🔏 Privacy Settings',  
                Row(
                    Column(
                        Field('is_private_name', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('is_private_email', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),
                    Column(
                        Field('is_private_location', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),                
                    css_class='form-row'
                ),
                Div( 
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>Privacy settings determine what is visible to users. </strong><br>
                                    Checking <i>private name</i> hides your name on all public pages. &nbsp;If you join a club, club members will see your name on club pages.<br>
                                    Checking <i>private email</i> or <i>private location</i> hides this personal data from all users.</small>
                        </div>
                    """),      
                ),                  
                css_class='mb-3 section-bordered'
            ),         

            Fieldset(
                '👤 Preferences',  
                Row(
                    Column(
                        Field('prefer_tile_view', css_class='form-check'),
                        css_class='form-group col-md-4 mb-3'
                    ),            
                    css_class='form-row'
                ),
                Div( 
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>Choosing the Tile View preference displays Aquarist Fishrooms in Tile View by default. </strong><br>
                                    Unchecking <i>Tile View</i> displays Fishrooms as <i>List View</i> by default.<br>
                                    When viewing Fishroom pages you can toggle between Tile and List Views at any time. 
                        </div>
                    """),      
                ),                  
                css_class='mb-3 section-bordered'
            ),         


            Fieldset(
                '🌐 Social Media',
                Div(
                    Field('instagram_url', css_class='mb-1'),
                    Field('facebook_url', css_class='mb-1'),
                    Field('youtube_url', css_class='mb-1'),
                    css_class='social-media-fields-custom'  # Add custom class
                ), 
                Div( 
                    HTML("""
                        <div class="alert alert-info mb-3">
                            <small>💡 <strong>Customize your Profile with links to your Social Media pages. &nbsp;&nbsp;</strong> 
                                    These links will be displayed on your <i>Fishroom</i> page.</small>
                        </div>
                    """),      
                ),                                
                css_class='mb-3 section-bordered'
            ),
            # Submit Buttons
            FormActions(
                Submit('submit', 'Save Profile', css_class='btn btn-success btn-lg'),
                HTML('<a href="{{ request.META.HTTP_REFERER }}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )

class UserProfileFormCares(ModelForm):
    """Simplified user profile form for CARES Site 2 - no privacy, preferences, or social media fields."""
    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'state', 'country']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = 'post'
        self.helper.form_class = 'form-horizontal user-profile-form'
        self.helper.label_class = 'col-md-2 col-form-label fw-bold'
        self.helper.field_class = 'col-md-10'

        self.fields['first_name'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['last_name'].widget.attrs.update({
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['state'].widget.attrs.update({
            'placeholder': 'e.g. Massachusetts or MA (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })
        self.fields['country'].widget.attrs.update({
            'placeholder': 'e.g. USA, Canada, Norway ... (may be left blank)',
            'style': 'max-width: 500px;',
            'class': 'form-control'
        })

        self.helper.layout = Layout(
            Div(
                Field('first_name', css_class='mb-1'),
                Field('last_name', css_class='mb-1'),
                Field('state', css_class='mb-1'),
                Field('country', css_class='mb-1'),
                css_class='mb-3'
            ),
            FormActions(
                Submit('submit', 'Save Profile', css_class='btn btn-success btn-lg'),
                HTML('<a href="{% url \'userProfile\' %}" class="btn btn-secondary btn-lg ms-2">Cancel</a>'),
                css_class='mt-2'
            )
        )

class EmailAquaristForm (ModelForm):
    class Meta:
        model = UserEmail
        fields = '__all__'
        exclude = ['name', 'send_to', 'send_from']     
        widgets = { 'email_subject':      forms.Textarea(attrs={'rows':1,'cols':50}),
                    'email_text':         forms.Textarea(attrs={'rows':10,'cols':50}),}       

class ImportCsvForm (ModelForm):
    # Explicit field list, not '__all__': ImportArchive.source (default CSV)
    # must never be user-editable, and import_csv_file is blank=True on the
    # model only for CSO_SYNC batches - every CSV upload still requires a file.
    class Meta:
        model = ImportArchive
        fields = ['import_csv_file']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['import_csv_file'].required = True

class ImportSpeciesCollectionLocationsForm(forms.Form):
    csv_file = forms.FileField()

class ImportSpeciesInstanceCollectionLocationsForm(forms.Form):
    csv_file = forms.FileField()

class CustomSignupForm(SignupForm):
    """To require firstname and lastname when signing up"""
    first_name = forms.CharField(max_length=30, label='First Name')
    last_name = forms.CharField(max_length=30, label='Last Name')
    # TODO: add captcha
    #captcha = ReCaptchaField(widget=ReCaptchaV2Invisible)

    def signup(self, request, user):
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        user.save()
        return user

class CustomResetPasswordForm(ResetPasswordForm):
    pass
    # TODO: add captcha
    #captcha = ReCaptchaField(widget=ReCaptchaV2Invisible)


class SpeciesImportStagingForm(ModelForm):
    """
    Form for reviewing and approving/rejecting an individual staging record.

    final_description/final_local_distribution (PASS2_SCOPE.md 4.3) are the
    reviewer's own text for a CSO_SYNC batch - pre-filled with ASN's current
    text by the view. Left unchanged = keep ASN's text. Edited = the
    reviewer's own wording. Copied from CSO's proposed text (via the "Use
    CSO text" button in the template) = accept CSO's wording verbatim (D1) -
    there's no separate flag for this: commit_species_import_staging detects
    it by comparing the final text to CSO's proposed text and attributes a
    SpeciesReferenceLink automatically.

    CSV batches use the final text the same way (pre-filled at staging), plus
    an accept_<field> checkbox per changed non-text field (accept_fields),
    stored as changed_fields[field]['accept'] for the commit to honour.

    text_fields limits which final_* fields this form handles - a final-text
    box the page doesn't show must not be wiped by a POST that lacks it.
    """
    class Meta:
        model = SpeciesImportStaging
        fields = ['review_status', 'review_notes', 'final_description', 'final_local_distribution']
        widgets = {
            'review_status': forms.RadioSelect(attrs={'class': 'btn-check'}),   # rendered as a button group
            'review_notes': forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}),
            'final_description': forms.Textarea(attrs={'rows': 6, 'class': 'form-control'}),
            'final_local_distribution': forms.Textarea(attrs={'rows': 2, 'class': 'form-control'}),
        }

    def __init__(self, *args, accept_fields=(), text_fields=None, **kwargs):
        super().__init__(*args, **kwargs)
        # 'Approved with Override' commits exactly like 'Approved' now that the
        # accept checkboxes decide which fields are written, so reviewers aren't
        # offered it. Older rows still holding it show as Approved here.
        override = SpeciesImportStaging.ReviewStatus.APPROVED_OVERRIDE
        self.fields['review_status'].choices = [
            choice for choice in self.fields['review_status'].choices if choice[0] != override
        ]
        if self.instance.review_status == override:
            self.initial['review_status'] = SpeciesImportStaging.ReviewStatus.APPROVED
        self.accept_fields = list(accept_fields)
        changed_fields = self.instance.changed_fields or {}
        for field in self.accept_fields:
            self.fields[f'accept_{field}'] = forms.BooleanField(
                required=False,
                initial=bool(changed_fields.get(field, {}).get('accept')),
                widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            )
        if text_fields is not None:
            for field in ('description', 'local_distribution'):
                if field not in text_fields:
                    del self.fields[f'final_{field}']

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self.accept_fields:
            changed_fields = dict(instance.changed_fields or {})
            for field in self.accept_fields:
                entry = dict(changed_fields.get(field) or {})
                entry['accept'] = self.cleaned_data.get(f'accept_{field}', False)
                changed_fields[field] = entry
            instance.changed_fields = changed_fields
        if commit:
            instance.save()
        return instance

    def clean_final_description(self):
        return normalize_species_text(self.cleaned_data.get('final_description'), keep_linebreaks=True)

    def clean_final_local_distribution(self):
        return normalize_species_text(self.cleaned_data.get('final_local_distribution'), keep_linebreaks=True)


class SpeciesFeedbackForm(ModelForm):
    class Meta:
        model = SpeciesFeedback
        fields = ['email', 'comment', 'species_image', 'species_photo_credit']
        widgets = {
            'comment': forms.Textarea(attrs={
                'rows': 8,
                'maxlength': '2500',
                'placeholder': 'Please describe your feedback, suggested changes, or additional information about this species...',
                'class': 'form-control',
                'id': 'id_comment',
            }),
            'email': forms.EmailInput(attrs={
                'placeholder': 'your@email.com',
                'class': 'form-control',
            }),
            'species_photo_credit': forms.TextInput(attrs={
                'placeholder': 'Name of photographer or source',
                'class': 'form-control',
            }),
        }
        labels = {
            'email': 'Your Email Address',
            'comment': 'Comment / Feedback',
            'species_image': 'Species Image (optional)',
            'species_photo_credit': 'Photo Credit (optional)',
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        if self.user and self.user.is_authenticated:
            del self.fields['email']
        else:
            self.fields['email'].required = True            


class ProxyMemberImportForm(forms.Form):
    """
    Form for club admins to bulk-import proxy members.

    Accepts a newline- or comma-separated list of email addresses.
    Each address is validated individually; invalid addresses are
    reported to the admin rather than silently skipped.
    """
    email_list = forms.CharField(
        label='Email addresses',
        widget=forms.Textarea(attrs={
            'rows': 10,
            'placeholder': 'Enter one email address per line, or comma-separated',
            'class': 'form-control',
        }),
        help_text='One email per line (or comma-separated). Existing accounts are skipped and reported.',
    )

    def clean_email_list(self):
        raw = self.cleaned_data.get('email_list', '')
        # Support both newline and comma as separators
        raw_emails = re.split(r'[\n,]+', raw)
        valid = []
        invalid = []
        for addr in raw_emails:
            addr = addr.strip().lower()
            if not addr:
                continue
            try:
                validate_email(addr)
                valid.append(addr)
            except Exception:
                invalid.append(addr)
        if invalid:
            raise forms.ValidationError(
                f'The following are not valid email addresses: {", ".join(invalid)}'
            )
        if not valid:
            raise forms.ValidationError('Please enter at least one valid email address.')
        return valid
