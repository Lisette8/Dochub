from django.urls import path

from . import views

app_name = "profils"

urlpatterns = [
    path("", views.fiche, name="fiche"),
    path("modifier/", views.modifier, name="modifier"),
    path("importer/", views.importer, name="importer"),
    path("importer/annuler/", views.annuler_import, name="annuler_import"),
    path("cv/", views.document, name="document"),
    path("cv/supprimer/", views.supprimer_document, name="supprimer_document"),
    path("telecharger/pdf/", views.telecharger_pdf, name="pdf"),
    path("telecharger/image/", views.telecharger_image, name="image"),
    path("administration/<int:pk>/", views.admin_fiche, name="admin_fiche"),
    path("administration/<int:pk>/cv/", views.admin_document, name="admin_document"),
    path("administration/<int:pk>/pdf/", views.admin_pdf, name="admin_pdf"),
    path("administration/<int:pk>/image/", views.admin_image, name="admin_image"),
]
