from django import forms


class BasePendingActionResponseForm(forms.Form):
    """Base form for pending-action response POSTs."""


class ConfirmPendingActionForm(BasePendingActionResponseForm):
    confirm = forms.BooleanField(initial=True, required=True, widget=forms.HiddenInput)


class CaresClarificationResponseForm(BasePendingActionResponseForm):
    """
    Response to a "needs clarification" (Pending) CARES status email: the aquarist
    edits Species Source in place and/or uploads a replacement verification photo.
    Nothing else on the registration is editable from the link.
    """
    species_source = forms.CharField(
        label='Species Source',
        widget=forms.Textarea(attrs={'rows': 5, 'class': 'form-control'}),
    )
    updated_photo = forms.ImageField(
        label='New photo',
        required=False,
        widget=forms.ClearableFileInput(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, current_source='', **kwargs):
        super().__init__(*args, **kwargs)
        self.current_source = (current_source or '').strip()
        self.fields['species_source'].initial = current_source

    def clean(self):
        cleaned_data = super().clean()
        species_source = (cleaned_data.get('species_source') or '').strip()
        if 'species_source' in cleaned_data and species_source == self.current_source and not cleaned_data.get('updated_photo'):
            raise forms.ValidationError('Please update your Species Source or upload a new photo.')
        cleaned_data['species_source'] = species_source
        return cleaned_data


class BapNotesRequiredForm(BasePendingActionResponseForm):
    spawning_notes = forms.CharField(
        label='Spawning notes',
        required=False,
        widget=forms.Textarea(attrs={'rows': 4}),
    )
    fry_rearing_notes = forms.CharField(
        label='Fry-rearing notes',
        required=False,
        widget=forms.Textarea(attrs={'rows': 4}),
    )

    def __init__(self, *args, missing_fields=None, **kwargs):
        super().__init__(*args, **kwargs)
        missing_fields = set(missing_fields or [])
        if 'spawning_notes' not in missing_fields:
            self.fields.pop('spawning_notes', None)
        if 'fry_rearing_notes' not in missing_fields:
            self.fields.pop('fry_rearing_notes', None)

    def clean(self):
        cleaned_data = super().clean()
        for field_name in self.fields.keys():
            value = (cleaned_data.get(field_name) or '').strip()
            if not value:
                self.add_error(field_name, 'This field is required.')
            cleaned_data[field_name] = value
        return cleaned_data