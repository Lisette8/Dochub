from django.contrib import admin

from .models import Activite, Rapport


@admin.register(Rapport)
class RapportAdmin(admin.ModelAdmin):
    list_display = ("titre", "date_debut", "date_fin", "statut", "archive", "created_at")
    list_filter = ("statut", "archive", "date_debut")
    search_fields = ("titre", "description", "note")
    readonly_fields = ("donnees", "resume_ia", "resume_valide_le", "priorites")

    def save_model(self, request, obj, form, change):
        if not obj.donnees and not obj.contenu:
            obj.figer()
        super().save_model(request, obj, form, change)


@admin.register(Activite)
class ActiviteAdmin(admin.ModelAdmin):
    list_display = ("type", "utilisateur", "objet_id", "created_at")
    list_filter = ("type", "created_at")
