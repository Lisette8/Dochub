from django.contrib import admin

from .models import (
    AlerteTechnique, AnalyseInscription, EvaluationParticipant, JournalAudit, RectificationEvaluation,
    TentativeInscription,
)


@admin.register(AnalyseInscription)
class AnalyseInscriptionAdmin(admin.ModelAdmin):
    list_display = ("participation", "coherence", "historique", "risque", "traitement", "analyse_le")
    list_filter = ("coherence", "historique", "risque", "traitement")
    readonly_fields = [f.name for f in AnalyseInscription._meta.fields]


@admin.register(AlerteTechnique)
class AlerteTechniqueAdmin(admin.ModelAdmin):
    list_display = ("regle", "evenement", "utilisateur", "gravite", "nb_tentatives", "statut", "periode_fin")
    list_filter = ("regle", "gravite", "statut")


@admin.register(TentativeInscription)
class TentativeInscriptionAdmin(admin.ModelAdmin):
    list_display = ("action", "succes", "evenement", "utilisateur", "cree_le")
    list_filter = ("action", "succes")
    readonly_fields = [f.name for f in TentativeInscription._meta.fields]


class RectificationInline(admin.TabularInline):
    model = RectificationEvaluation
    extra = 0
    readonly_fields = ("auteur", "motif", "avant", "apres", "cree_le")
    can_delete = False


@admin.register(EvaluationParticipant)
class EvaluationParticipantAdmin(admin.ModelAdmin):
    list_display = ("participation", "auteur", "incident_documente", "version", "modifie_le")
    inlines = [RectificationInline]


@admin.register(JournalAudit)
class JournalAuditAdmin(admin.ModelAdmin):
    list_display = ("cree_le", "action", "acteur", "resume")
    list_filter = ("action",)
    readonly_fields = [f.name for f in JournalAudit._meta.fields]
