from django.urls import path

from .views import (
    CaresClarificationView, CaresRegistrationUpdateView, ClubInviteOptOutView, PendingActionConfirmView, ProxyActivationView,
    SpeciesInstanceUpdateView, pending_action_confirmation_complete,
)

urlpatterns = [
    path('confirm/completed/', pending_action_confirmation_complete, name='pending_action_confirmation_complete'),
    path('confirm/<str:token>/', PendingActionConfirmView.as_view(), name='pending_action_confirm'),
    path('activate/<str:token>/', ProxyActivationView.as_view(), name='proxy_activate'),
    path('opt-out/<str:token>/', ClubInviteOptOutView.as_view(), name='club_invite_opt_out'),
    path('cares-update/<str:token>/', CaresRegistrationUpdateView.as_view(), name='cares_registration_update'),
    path('species-update/<str:token>/', SpeciesInstanceUpdateView.as_view(), name='species_instance_update'),
    path('cares-clarification/<str:token>/', CaresClarificationView.as_view(), name='cares_clarification'),
]
