from django.urls import path

from . import views

app_name = "statistiques"

urlpatterns = [
    # US-15 : Tableau de bord des compteurs globaux
    path("", views.compteurs, name="compteurs"),

    # US-54 : Export CSV des statistiques de la période
    path("export.csv", views.export_csv, name="export_csv"),

    # US-33 : Liste des rapports et filtres
    path("rapports/", views.rapport_list, name="rapport_list"),

    # US-32 : Génération d'un rapport
    path("rapports/generer/", views.rapport_generer, name="rapport_generer"),
    path("rapports/mois/", views.rapport_du_mois, name="rapport_du_mois"),

    # US-51 : Consultation et mise à jour statut/note
    path("rapports/<int:pk>/", views.rapport_detail, name="rapport_detail"),
    path("rapports/<int:pk>/modifier/", views.rapport_modifier, name="rapport_modifier"),
    path("rapports/<int:pk>/statut/", views.rapport_statut, name="rapport_statut"),

    # US-15 : chiffres d'un rapport créé avant le sprint 3
    path("rapports/<int:pk>/calculer/", views.rapport_calculer, name="rapport_calculer"),

    # US-54 : export d'un rapport
    path("rapports/<int:pk>/export.csv", views.rapport_csv, name="rapport_csv"),
    path("rapports/<int:pk>/export.pdf", views.rapport_pdf, name="rapport_pdf"),

    # US-98 et US-99 : aide de l'IA
    path("rapports/<int:pk>/resume/", views.rapport_resume, name="rapport_resume"),
    path("rapports/<int:pk>/priorites/", views.rapport_priorites, name="rapport_priorites"),

    # US-52 : Archiver / Supprimer
    path("rapports/<int:pk>/archiver/", views.rapport_archiver, name="rapport_archiver"),
    path("rapports/<int:pk>/supprimer/", views.rapport_supprimer, name="rapport_supprimer"),
]
