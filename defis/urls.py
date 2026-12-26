from django.urls import path

from . import views, views_gestion as gestion

app_name = "defis"

urlpatterns = [
    path("", views.mes_defis, name="mes_defis"),
    path("<int:pk>/", views.evenement, name="evenement"),
    path("<int:pk>/classement/", views.classement, name="classement"),
    path("<int:pk>/pseudonyme/", views.pseudonyme, name="pseudonyme"),
    path("defi/<int:pk>/commencer/", views.commencer, name="commencer"),
    path("tentatives/<int:pk>/", views.repondre, name="repondre"),
    path("tentatives/<int:pk>/enregistrer/", views.enregistrer, name="enregistrer"),
    path("tentatives/<int:pk>/soumettre/", views.soumettre, name="soumettre"),
    path("tentatives/<int:pk>/resultat/", views.resultat, name="resultat"),

    path("gestion/<int:pk>/", gestion.studio, name="studio"),
    path("gestion/<int:pk>/etat/", gestion.etat, name="etat"),
    path("gestion/<int:pk>/configuration/", gestion.configurer, name="configurer"),
    path("gestion/<int:pk>/generer/", gestion.generer, name="generer"),
    path("gestion/<int:pk>/publier/", gestion.publier, name="publier"),
    path("gestion/<int:pk>/verifications/", gestion.verifications, name="verifications"),
    path("gestion/<int:pk>/resultats/", gestion.resultats, name="resultats"),
    path("gestion/<int:pk>/ressources/", gestion.ressources, name="ressources"),
    path("gestion/ressources/<int:pk>/", gestion.ressource_modifier, name="ressource_modifier"),
    path("gestion/ressources/<int:pk>/action/", gestion.ressource_action, name="ressource_action"),
    path("gestion/ressources/<int:pk>/fichier/", gestion.ressource_fichier, name="ressource_fichier"),
    path("gestion/defis/<int:pk>/", gestion.defi_modifier, name="defi_modifier"),
    path("gestion/defis/<int:pk>/apercu/", gestion.defi_apercu, name="defi_apercu"),
    path("gestion/defis/<int:pk>/action/", gestion.defi_action, name="defi_action"),
    path("gestion/reponses/<int:pk>/", gestion.reponse_valider, name="reponse_valider"),
]
