from datetime import timedelta

from django.contrib import admin, messages
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from . import inscriptions, services
from .models import AvisEvenement, Evenement, Notification, Participation, avec_nb_inscrits


class PeriodeEvenementFilter(admin.SimpleListFilter):
    """Filtre "À venir / Passés" dans la colonne de droite de l'admin."""

    title = "période"
    parameter_name = "periode"

    def lookups(self, request, model_admin):
        return (
            ("a_venir", "À venir"),
            ("passes", "Passés"),
        )

    def queryset(self, request, queryset):
        maintenant = timezone.now()
        if self.value() == "a_venir":
            return queryset.filter(date_evenement__gte=maintenant)
        if self.value() == "passes":
            return queryset.filter(date_evenement__lt=maintenant)
        return queryset


class ParticipationInline(admin.TabularInline):
    """Liste des participants directement dans la fiche d'un événement."""

    model = Participation
    extra = 0
    fields = ("utilisateur", "statut", "date_inscription", "expiration_proposition", "present",
              "rappel_j1_envoye", "rappel_h2_envoye")
    readonly_fields = ("date_inscription", "expiration_proposition", "rappel_j1_envoye", "rappel_h2_envoye")
    autocomplete_fields = ("utilisateur",)


@admin.register(Evenement)
class EvenementAdmin(admin.ModelAdmin):
    # Colonnes affichées dans la liste (+ boutons Modifier / Supprimer)
    list_display = (
        "titre", "categorie", "statut", "date_evenement", "lieu", "a_venir", "participants",
        "cree_par", "boutons_actions",
    )
    list_display_links = ("titre",)

    # UPDATE rapide : date et lieu modifiables directement dans la liste
    list_editable = ("date_evenement", "lieu")

    # Filtres (colonne de droite) et recherche
    list_filter = (PeriodeEvenementFilter, "statut", "categorie", "mode", "date_evenement")
    search_fields = ("titre", "description", "lieu")
    date_hierarchy = "date_evenement"
    ordering = ("date_evenement",)
    list_per_page = 20

    # Actions groupées (cases à cocher + menu "Action")
    actions = ["publier_evenements", "annuler_evenements", "reporter_d_une_semaine",
               "supprimer_evenements_passes"]

    # Formulaire de création / modification
    fieldsets = (
        ("Informations", {"fields": ("titre", "categorie", "categorie_autre", "description")}),
        ("Date et lieu", {"fields": ("date_evenement", "date_fin", "mode", "lieu", "plateforme_visio", "lien_visio",
                                     "planning_hybride")}),
        ("Inscriptions", {"fields": ("capacite",)}),
        ("Publication", {"fields": ("statut", "motif_annulation", "date_annulation")}),
        ("Suivi", {"fields": ("cree_par", "co_organisateurs", "created_at", "updated_at")}),
    )
    filter_horizontal = ("co_organisateurs",)
    readonly_fields = ("cree_par", "created_at", "updated_at", "date_annulation")

    # Boutons "Enregistrer" et "Supprimer" aussi en haut du formulaire
    save_on_top = True

    # Participants affichés en bas de la fiche de l'événement
    inlines = [ParticipationInline]

    def get_queryset(self, request):
        # Nombre d'inscrits calculé en une seule requête SQL (compatible Oracle)
        return avec_nb_inscrits(super().get_queryset(request))

    # ------------------------------------------------------------------
    # Colonnes calculées
    # ------------------------------------------------------------------
    @admin.display(boolean=True, description="À venir")
    def a_venir(self, obj):
        return obj.est_a_venir

    @admin.display(description="Participants", ordering="nb_inscrits")
    def participants(self, obj):
        texte = f"{obj.nb_inscrits} (illimité)" if obj.capacite is None else f"{obj.nb_inscrits} / {obj.capacite}"
        if obj.nb_attente or obj.nb_proposees:
            texte += f" · {obj.nb_attente + obj.nb_proposees} en attente"
        return texte

    @admin.display(description="Actions")
    def boutons_actions(self, obj):
        url_modifier = reverse("admin:evenements_evenement_change", args=[obj.pk])
        url_supprimer = reverse("admin:evenements_evenement_delete", args=[obj.pk])
        return format_html(
            '<a class="button" href="{}" style="margin-right:6px;">Modifier</a>'
            '<a class="button" href="{}" style="background:#ba2121;color:#fff;">Supprimer</a>',
            url_modifier,
            url_supprimer,
        )

    # ------------------------------------------------------------------
    # CREATE / UPDATE : mêmes notifications que l'interface DocHub (EV-04)
    # ------------------------------------------------------------------
    def save_model(self, request, obj, form, change):
        avant = services.capturer(obj) if change else None
        # À la création, l'admin connecté est enregistré comme créateur
        if not change and obj.cree_par is None:
            obj.cree_par = request.user
        if obj.est_annule and not obj.date_annulation:
            obj.date_annulation = timezone.now()
        if not obj.est_annule:
            obj.date_annulation = None
        super().save_model(request, obj, form, change)
        nb = services.apres_enregistrement(avant, obj)
        if change:
            inscriptions.remplir_places(obj.pk)   # capacité augmentée : liste d'attente servie
        if nb:
            self.message_user(request, f"{nb} inscrit(s) prévenu(s) du changement.", messages.INFO)

    @admin.action(description="Publier les brouillons sélectionnés")
    def publier_evenements(self, request, queryset):
        nb, incomplets, conflits = 0, [], []
        for evenement in queryset.filter(statut=Evenement.Statut.BROUILLON):
            if evenement.champs_manquants_publication():
                incomplets.append(evenement.titre)
                continue
            if evenement.conflit_de_lieu():
                conflits.append(evenement.titre)
                continue
            services.publier(evenement)
            nb += 1
        self.message_user(request, f"{nb} événement(s) publié(s).", messages.SUCCESS)
        if incomplets:
            self.message_user(
                request,
                "Non publiés car incomplets (tous les champs sont obligatoires) : " + ", ".join(incomplets),
                messages.WARNING,
            )
        if conflits:
            self.message_user(
                request, "Non publiés car le lieu est déjà occupé : " + ", ".join(conflits), messages.WARNING,
            )

    @admin.action(description="Annuler les événements sélectionnés (inscrits prévenus)")
    def annuler_evenements(self, request, queryset):
        nb = 0
        for evenement in queryset.exclude(statut=Evenement.Statut.ANNULE):
            services.annuler(evenement)
            nb += 1
        self.message_user(request, f"{nb} événement(s) annulé(s).", messages.SUCCESS)

    @admin.action(description="Reporter les événements sélectionnés d'une semaine")
    def reporter_d_une_semaine(self, request, queryset):
        nb, conflits = 0, []
        for evenement in queryset.exclude(date_evenement__isnull=True).order_by("-date_evenement"):
            avant = services.capturer(evenement)
            evenement.date_evenement += timedelta(days=7)
            if evenement.date_fin:
                evenement.date_fin += timedelta(days=7)
            if evenement.est_publie and evenement.conflit_de_lieu():
                conflits.append(evenement.titre)
                continue
            evenement.save(update_fields=["date_evenement", "date_fin", "updated_at"])
            services.apres_enregistrement(avant, evenement)
            nb += 1
        self.message_user(
            request,
            f"{nb} événement(s) reporté(s) d'une semaine (inscrits prévenus).",
            messages.SUCCESS,
        )
        if conflits:
            self.message_user(
                request, "Non reportés car le lieu est déjà occupé : " + ", ".join(conflits), messages.WARNING,
            )

    # ------------------------------------------------------------------
    # DELETE : les inscrits d'un événement à venir sont prévenus
    # ------------------------------------------------------------------
    def delete_model(self, request, obj):
        services.notifier_suppression(obj)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for evenement in queryset:
            services.notifier_suppression(evenement)
        super().delete_queryset(request, queryset)

    @admin.action(description="Supprimer les événements passés parmi la sélection")
    def supprimer_evenements_passes(self, request, queryset):
        passes = queryset.filter(date_evenement__lt=timezone.now())
        nb = passes.count()
        if nb == 0:
            self.message_user(
                request,
                "Aucun événement passé dans la sélection.",
                messages.WARNING,
            )
            return
        passes.delete()
        self.message_user(
            request,
            f"{nb} événement(s) passé(s) supprimé(s).",
            messages.SUCCESS,
        )


@admin.register(Participation)
class ParticipationAdmin(admin.ModelAdmin):
    """Gestion de toutes les inscriptions aux événements (US-28) et de la liste d'attente (EV-07)."""

    list_display = ("utilisateur", "evenement", "statut", "date_inscription", "expiration_proposition",
                    "present", "rappel_j1_envoye", "rappel_h2_envoye", "invitation_avis_envoyee")
    list_editable = ("present",)
    list_filter = ("statut", "present", "rappel_j1_envoye", "rappel_h2_envoye", "evenement", "date_inscription")
    search_fields = (
        "utilisateur__email", "utilisateur__first_name", "utilisateur__last_name",
        "evenement__titre",
    )
    autocomplete_fields = ("utilisateur", "evenement")
    readonly_fields = ("date_inscription",)
    date_hierarchy = "date_inscription"
    list_select_related = ("utilisateur", "evenement")
    list_per_page = 20


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    """Historique des notifications envoyées (EV-04)."""

    list_display = ("titre", "destinataire", "type", "evenement", "lue", "created_at")
    list_filter = ("type", "lue", "created_at")
    search_fields = ("titre", "destinataire__email", "destinataire__last_name")
    list_select_related = ("destinataire", "evenement")
    readonly_fields = ("destinataire", "evenement", "type", "titre", "message", "created_at")
    date_hierarchy = "created_at"
    list_per_page = 30

    def has_add_permission(self, request):
        return False


@admin.register(AvisEvenement)
class AvisEvenementAdmin(admin.ModelAdmin):
    """Avis des participants (EV-11) : consultation et modération."""

    list_display = ("evenement", "auteur", "note", "created_at", "updated_at")
    list_filter = ("note", "created_at")
    search_fields = (
        "participation__evenement__titre", "participation__utilisateur__email",
        "participation__utilisateur__last_name", "commentaire",
    )
    list_select_related = ("participation__evenement", "participation__utilisateur")
    readonly_fields = ("participation", "created_at", "updated_at")
    date_hierarchy = "created_at"
    list_per_page = 30

    @admin.display(description="événement", ordering="participation__evenement__titre")
    def evenement(self, obj):
        return obj.participation.evenement.titre

    @admin.display(description="auteur", ordering="participation__utilisateur__last_name")
    def auteur(self, obj):
        u = obj.participation.utilisateur
        return u.get_full_name() or u.email

    def has_add_permission(self, request):
        return False