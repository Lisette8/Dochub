from django.urls import path

from . import views

app_name = "evenements"

urlpatterns = [
    # Pages communes (tout utilisateur connecté)
    path("", views.liste, name="liste"),
    path("suggestions/", views.suggestions, name="suggestions"),
    path("pour-vous/", views.pour_vous, name="pour_vous"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/similaires/", views.similaires, name="similaires"),
    path("<int:pk>/favori/", views.favori, name="favori"),
    path("<int:pk>/ics/", views.ics, name="ics"),
    path("<int:pk>/inscription/", views.inscription, name="inscription"),
    path("<int:pk>/desinscription/", views.desinscription, name="desinscription"),
    path("<int:pk>/confirmer-place/", views.confirmer_place, name="confirmer_place"),
    path("<int:pk>/refuser-place/", views.refuser_place, name="refuser_place"),
    path("mes-inscriptions/", views.mes_inscriptions, name="mes_inscriptions"),

    # Avis et note après l'événement (EV-11)
    path("<int:pk>/avis/", views.avis_enregistrer, name="avis_enregistrer"),
    path("<int:pk>/avis/supprimer/", views.avis_supprimer, name="avis_supprimer"),

    # Notifications (EV-04)
    path("notifications/", views.notifications, name="notifications"),
    path("notifications/tout-lire/", views.notifications_tout_lire, name="notifications_tout_lire"),
    path("notifications/<int:pk>/ouvrir/", views.notification_ouvrir, name="notification_ouvrir"),

    # Administration (rôle Administrateur)
    path("gestion/", views.gestion, name="gestion"),
    path("gestion/creer/", views.creer, name="creer"),
    path("gestion/creneaux/", views.suggerer_creneaux, name="suggerer_creneaux"),
    path("gestion/visio/creer/", views.visio_creer, name="visio_creer"),
    path("gestion/<int:pk>/modifier/", views.modifier, name="modifier"),
    path("gestion/<int:pk>/supprimer/", views.supprimer, name="supprimer"),
    path("gestion/<int:pk>/publier/", views.publier, name="publier"),
    path("gestion/<int:pk>/annuler/", views.annuler, name="annuler"),
    path("gestion/<int:pk>/retablir/", views.retablir, name="retablir"),

    # Participants et exports (EV-05)
    path("gestion/<int:pk>/participants/", views.participants, name="participants"),
    path("gestion/<int:pk>/participants/export.<str:format>", views.export_participants,
         name="export_participants"),
    path("gestion/<int:pk>/participants/imprimer/", views.imprimer_participants,
         name="imprimer_participants"),
    path("gestion/participations/<int:pk>/presence/", views.presence, name="presence"),
    path("gestion/participations/<int:pk>/retirer/", views.retirer, name="retirer"),
]
