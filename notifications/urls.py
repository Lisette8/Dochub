from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path("<int:pk>/supprimer/", views.supprimer, name="supprimer"),
    path("lues/", views.marquer_lues, name="marquer_lues"),
]
