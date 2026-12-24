from django import template

from actualites.models import Actualite

register = template.Library()


@register.simple_tag
def actualites_epinglees(limite=3):
    """Actualités publiées et épinglées, les plus récentes d'abord."""
    return Actualite.objects.filter(
        statut=Actualite.Statut.PUBLIE, epinglee=True
    ).order_by("-created_at")[:limite]