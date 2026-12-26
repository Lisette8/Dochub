from django.urls import path

from . import views

app_name = "support"

urlpatterns = [
    path("", views.TicketListView.as_view(), name="liste"),
    path("nouveau/", views.TicketCreateView.as_view(), name="creer"),
    path("suggerer/", views.TicketSuggestionView.as_view(), name="suggerer"),
    path("similaires/", views.TicketSimilairesView.as_view(), name="similaires"),
    path("<int:pk>/", views.TicketDetailView.as_view(), name="detail"),
    path("<int:pk>/modifier/", views.TicketUpdateView.as_view(), name="modifier"),
    path("<int:pk>/repondre/", views.TicketReplyView.as_view(), name="repondre"),
    path("gestion/", views.AdminTicketListView.as_view(), name="gestion"),
    path("gestion/parametres/", views.AdminParametresView.as_view(), name="gestion_parametres"),
    path("gestion/<int:pk>/", views.AdminTicketDetailView.as_view(), name="gestion_detail"),
    path("gestion/<int:pk>/modifier/", views.AdminTicketModifierView.as_view(), name="gestion_modifier"),
    path("gestion/<int:pk>/repondre/", views.AdminTicketReplyView.as_view(), name="gestion_repondre"),
    path("gestion/<int:pk>/proposition/", views.AdminTicketPropositionView.as_view(), name="gestion_proposition"),
    path("gestion/<int:pk>/statut/", views.AdminTicketStatutView.as_view(), name="gestion_statut"),
    path("gestion/<int:pk>/assigner/", views.AdminTicketAssignerView.as_view(), name="gestion_assigner"),
    path("gestion/<int:pk>/archiver/", views.AdminTicketArchiverView.as_view(), name="gestion_archiver"),
]
