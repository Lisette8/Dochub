from django.urls import path, re_path

from . import assistant_views, views, views_qdrant

app_name = "DocumentApp"

urlpatterns = [
    path("assistant/", assistant_views.assistant, name="assistant"),
    path("assistant/ask/", assistant_views.assistant_ask, name="assistant_ask"),
    path("assistant/reset/", assistant_views.assistant_reset, name="assistant_reset"),
    path(
        "assistant/demo/",
        assistant_views.AssistantLLMDemoView.as_view(),
        name="assistant_demo",
    ),

    path(
        "qdrant/search/",
        views_qdrant.QdrantSearchView.as_view(),
        name="qdrant_search",
    ),
    re_path(
        r"^qdrant/$",
        views_qdrant.QdrantCollectionsView.as_view(),
        name="qdrant_collections",
    ),
    re_path(
        r"^qdrant/(?P<name>[A-Za-z0-9_-]{1,64})/action/$",
        views_qdrant.QdrantCollectionActionView.as_view(),
        name="qdrant_action",
    ),
    re_path(
        r"^qdrant/(?P<name>[A-Za-z0-9_-]{1,64})/$",
        views_qdrant.QdrantCollectionDetailView.as_view(),
        name="qdrant_detail",
    ),

    # Espace utilisateur (consultation des documents)
    path("", views.DocumentListView.as_view(), name="liste"),
    path("document-liste/", views.DocumentListView.as_view(), name="document_list"),
    path("<int:pk>/telecharger/", views.document_download, name="telecharger"),
    path("<int:pk>/apercu/", views.document_preview, name="apercu"),
    path("<int:pk>/apercu/pdf/", views.document_preview_pdf, name="apercu_pdf"),

    # Espace administrateur (gestion, dépôt, modification, suppression)
    path("gestion/", views.AdminDocumentListView.as_view(), name="gestion"),
    path("gestion/ajouter/", views.AdminDocumentCreateView.as_view(), name="gestion_ajouter"),
    path(
        "gestion/traitements/",
        views.AdminDocumentProcessingView.as_view(),
        name="gestion_traitements",
    ),
    path("gestion/<int:pk>/", views.AdminDocumentDetailView.as_view(), name="gestion_detail"),
    path(
        "gestion/<int:pk>/versions/<int:numero>/telecharger/",
        views.AdminDocumentVersionDownloadView.as_view(),
        name="version_telecharger",
    ),
    path(
        "gestion/<int:pk>/resume/",
        views.AdminDocumentSummaryView.as_view(),
        name="gestion_resume",
    ),
    path("gestion/<int:pk>/modifier/", views.AdminDocumentUpdateView.as_view(), name="gestion_modifier"),
    path("gestion/<int:pk>/supprimer/", views.AdminDocumentDeleteView.as_view(), name="gestion_supprimer"),

    # Rétrocompatibilité avec les anciens liens et tests
    path("ajouter/", views.AdminDocumentCreateView.as_view(), name="ajouter"),
    path("document-create/", views.AdminDocumentCreateView.as_view(), name="document_create"),
    path("<int:pk>/", views.AdminDocumentDetailView.as_view(), name="detail"),
    path("<int:pk>/modifier/", views.AdminDocumentUpdateView.as_view(), name="modifier"),
    path("<int:pk>/supprimer/", views.AdminDocumentDeleteView.as_view(), name="supprimer"),
]
