from django.contrib import admin

from .models import Notification


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("titre", "utilisateur", "niveau", "lue", "cree_le")
    list_filter = ("niveau", "lue")
    search_fields = ("titre", "utilisateur__email")
