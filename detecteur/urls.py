from django.urls import path

from . import views

app_name = "detecteur"

urlpatterns = [
    path("", views.revue, name="revue"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/decision/", views.decision, name="decision"),
    path("<int:pk>/precisions/", views.precisions, name="precisions"),
    path("alertes/<int:pk>/examiner/", views.examiner_alerte, name="examiner_alerte"),
    path("evaluation/<int:pk>/", views.evaluation, name="evaluation"),
    path("clarification/<int:pk>/", views.repondre, name="repondre"),
    path("clarification/<int:pk>/ignorer/", views.ignorer, name="ignorer"),
]
