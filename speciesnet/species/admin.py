from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import User

# Register your models here.
from .models import Species, SpeciesComment, SpeciesReferenceLink, SpeciesCollectionLocation
from .models import SpeciesInstance, SpeciesInstanceLabel, SpeciesInstanceLogEntry, SpeciesMaintenanceLog, SpeciesMaintenanceLogEntry 
from .models import User, UserEmail, AquaristClub, AquaristClubMember, AquaristClubContactFilter, ImportArchive, BapImportBatch
from .models import BapSubmission, BapGenus, BapSpecies, BapLeaderboard, BapYear, CaresRegistration, CaresApprover
from .models import BapTier, BapLifetimeTotal, SmpLeaderboard, SmpLifetimeTotal
from .models import SpeciesFeedback, SpeciesAdmin
from .models import PageViewCount, PageViewMonthlySnapshot
from .services.bap_totals import refresh_aquarist_totals, refresh_club_tiers
from allauth.account.models import EmailAddress


class EmailAddressInline(admin.TabularInline):
    model = EmailAddress
    extra = 0
    #readonly_fields = ('email',)
    can_delete = True
    fields = ('email', 'verified', 'primary')

    def get_readonly_fields(self, request, obj=None):
        # Lock 'email' on existing email rows to protect verified addresses.
        # New blank rows are always editable, allowing email entry on a saved user.
        if obj and obj.pk and obj.emailaddress_set.exists():
            return ('email',)
        return ()    


class UserAdmin(BaseUserAdmin):
    fieldsets = BaseUserAdmin.fieldsets + (
        ('Permissions',  {'fields': ('is_admin', 'is_species_admin'),}          ),
        ('Privacy',      {'fields': ('is_private_name', 'is_private_location', 'is_proxy'),}       ),
        ('Social Media', {'fields': ('instagram_url', 'facebook_url', 'youtube_url'),} ),
    )
    #readonly_fields = ('date_joined', 'last_login')  # TODO enable when last_login is added back to the model 
    readonly_fields = ('date_joined',)  # Must be readonly
    list_filter  = BaseUserAdmin.list_filter +  ('is_admin', 'is_species_admin', 'is_private_name', 'is_private_location', 'is_proxy',)
    list_display = BaseUserAdmin.list_display + ('is_admin', 'is_species_admin', 'is_proxy','get_verified_status', 'date_joined',)
    inlines = [EmailAddressInline]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('emailaddress_set')

    # def get_verified_status(self, obj):
    #     email_address = next(
    #         (ea for ea in obj.emailaddress_set.all() if ea.primary), None
    #     )
    #     if email_address:
    #         return '✓ Verified' if email_address.verified else '✗ Unverified'
    #     return '- No Email'

    def get_verified_status(self, obj):
        all_user_emails = obj.emailaddress_set.all()
        primary_email = None
        for email_address in all_user_emails:
            if email_address.primary:
                primary_email = email_address
                break
        if primary_email is None:
            return '- No Email'
        elif primary_email.verified:
            return '✓ Verified'
        else:
            return '✗ Unverified'    
    
    get_verified_status.short_description = 'Email Status'


class EmailAddressAdmin(admin.ModelAdmin):
    list_display = ('email', 'user', 'verified', 'primary')
    list_filter = ('verified', 'primary')
    search_fields = ('email', 'user__username', 'user__email')
    readonly_fields = ('user',)
    actions = ['mark_as_verified', 'mark_as_unverified']

    def mark_as_verified(self, request, queryset):
        count = queryset.update(verified=True)
        self.message_user(request, f'{count} email(s) marked as verified.')
    mark_as_verified.short_description = 'Mark selected emails as verified'

    def mark_as_unverified(self, request, queryset):
        count = queryset.update(verified=False)
        self.message_user(request, f'{count} email(s) marked as unverified.')
    mark_as_unverified.short_description = 'Mark selected emails as unverified'

class SpeciesFeedbackAdmin(admin.ModelAdmin):
    list_display  = ('name', 'species', 'user', 'email', 'approved', 'created')
    list_filter   = ('approved', 'created')
    search_fields = ('name', 'comment', 'email')
    readonly_fields = ('name', 'created', 'reviewed_by', 'reviewed_at')

admin.site.register (User, UserAdmin)  
admin.site.register (UserEmail)


@admin.register(AquaristClub)
class AquaristClubAdmin(admin.ModelAdmin):
    # Never expose the raw encrypted keys in the admin — even to superusers.
    exclude = ('auction_fish_api_key', 'club_api_key')


admin.site.register (AquaristClubMember)


@admin.register(AquaristClubContactFilter)
class AquaristClubContactFilterAdmin(admin.ModelAdmin):
    list_display = ('club', 'user', 'opted_out', 'last_invited_at', 'invite_count')
    list_filter = ('club', 'opted_out')
    search_fields = ('user__username', 'user__email')
    raw_id_fields = ('user',)


class SpeciesModelAdmin(admin.ModelAdmin):
    list_display = ('name', 'category', 'cares_classification', 'render_cares', 'created')
    list_filter = ('category', 'cares_classification', 'render_cares')
    date_hierarchy = 'created'


admin.site.register(Species, SpeciesModelAdmin)
admin.site.register (SpeciesComment)
admin.site.register (SpeciesAdmin)
admin.site.register (SpeciesReferenceLink)


class SpeciesInstanceAdmin(admin.ModelAdmin):
    list_display = ('name', 'user', 'species', 'currently_keep', 'created')
    list_filter = ('currently_keep',)
    date_hierarchy = 'created'


admin.site.register(SpeciesInstance, SpeciesInstanceAdmin)
admin.site.register (SpeciesInstanceLabel)
admin.site.register (SpeciesInstanceLogEntry)
admin.site.register (SpeciesMaintenanceLog)
admin.site.register (SpeciesMaintenanceLogEntry)
admin.site.register (ImportArchive)


class BapSubmissionAdmin(admin.ModelAdmin):
    list_display = ('name', 'aquarist', 'club', 'species', 'status', 'points', 'created')
    list_filter = ('status', 'club')
    date_hierarchy = 'created'

    # keep the leaderboard totals current for edits made here (bap_totals)
    def save_model(self, request, obj, form, change):
        previous = BapSubmission.objects.filter(pk=obj.pk).values('aquarist_id', 'club_id').first() if change else None
        super().save_model(request, obj, form, change)
        refresh_aquarist_totals(obj.aquarist_id, obj.club_id)
        if previous and (previous['aquarist_id'], previous['club_id']) != (obj.aquarist_id, obj.club_id):
            refresh_aquarist_totals(previous['aquarist_id'], previous['club_id'])

    def delete_model(self, request, obj):
        aquarist_id, club_id = obj.aquarist_id, obj.club_id
        super().delete_model(request, obj)
        refresh_aquarist_totals(aquarist_id, club_id)


admin.site.register(BapSubmission, BapSubmissionAdmin)
admin.site.register (BapGenus)
admin.site.register (BapSpecies)
admin.site.register (BapLeaderboard)


class BapYearAdmin(admin.ModelAdmin):
    list_display = ('club', 'year_label', 'status', 'start_date', 'end_date', 'closed_at')
    list_filter = ('status', 'club')
    ordering = ('club', '-year_label')


admin.site.register(BapYear, BapYearAdmin)


class BapTierAdmin(admin.ModelAdmin):
    list_display = ('club', 'program', 'name', 'threshold_points', 'sort_order')
    list_filter = ('program', 'club')
    ordering = ('club', 'program', 'sort_order')

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        refresh_club_tiers(obj.club_id)

    def delete_model(self, request, obj):
        club_id = obj.club_id
        super().delete_model(request, obj)
        refresh_club_tiers(club_id)


admin.site.register(BapTier, BapTierAdmin)


class BapLifetimeTotalAdmin(admin.ModelAdmin):
    list_display = ('club', 'aquarist', 'points', 'species_count', 'cares_species_count', 'current_tier')
    list_filter = ('club', 'current_tier')
    ordering = ('club', '-points')


admin.site.register(BapLifetimeTotal, BapLifetimeTotalAdmin)


class SmpLeaderboardAdmin(admin.ModelAdmin):
    list_display = ('club', 'aquarist', 'bap_year', 'points', 'species_count', 'is_final')
    list_filter = ('club', 'bap_year', 'is_final')
    ordering = ('club', '-points')


admin.site.register(SmpLeaderboard, SmpLeaderboardAdmin)


class SmpLifetimeTotalAdmin(admin.ModelAdmin):
    list_display = ('club', 'aquarist', 'points', 'species_count', 'current_tier')
    list_filter = ('club', 'current_tier')
    ordering = ('club', '-points')


admin.site.register(SmpLifetimeTotal, SmpLifetimeTotalAdmin)


class CaresRegistrationAdmin(admin.ModelAdmin):
    list_display = ('name', 'aquarist_name', 'species', 'affiliate_club', 'status', 'date_requested')
    list_filter = ('status', 'affiliate_club')
    date_hierarchy = 'date_requested'


admin.site.register(CaresRegistration, CaresRegistrationAdmin)
admin.site.register (CaresApprover)
admin.site.register(SpeciesFeedback, SpeciesFeedbackAdmin)

@admin.register(SpeciesCollectionLocation)
class SpeciesCollectionLocationAdmin(admin.ModelAdmin):
    list_display  = ('species', 'name', 'created')
    list_filter   = ('species__category', 'species__global_region')
    search_fields = ('name', 'species__name')
    ordering      = ('species__name', 'name')


class PageViewCountAdmin(admin.ModelAdmin):
    list_display    = ('page_type', 'object_id', 'visitor_type', 'count')
    list_filter     = ('page_type', 'visitor_type')
    ordering        = ('page_type', 'object_id')
    readonly_fields = ('page_type', 'object_id', 'visitor_type', 'count')


class PageViewMonthlySummaryAdmin(admin.ModelAdmin):
    list_display    = ('page_type', 'object_id', 'visitor_type', 'year', 'month', 'count')
    list_filter     = ('page_type', 'visitor_type', 'year', 'month')
    ordering        = ('-year', '-month', 'page_type')
    readonly_fields = ('page_type', 'object_id', 'visitor_type', 'year', 'month', 'count')


admin.site.register(PageViewCount, PageViewCountAdmin)
admin.site.register(PageViewMonthlySnapshot, PageViewMonthlySummaryAdmin)
admin.site.register(BapImportBatch)
