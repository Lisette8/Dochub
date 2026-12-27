from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.urls import reverse_lazy
from django.views.generic import (
    CreateView, DeleteView, DetailView, ListView, UpdateView,
)

from users.permissions import AdminRequiredMixin

from .forms import ActualiteForm
from .models import Actualite

from django.shortcuts import get_object_or_404, redirect
from django.views import View

from . import semantique, suggestions
from django.http import JsonResponse

# ---------- Interface utilisateur ----------



class ActualiteListView(LoginRequiredMixin, ListView):
    template_name = "actualites/liste.html"
    context_object_name = "actualites"
    paginate_by = 9

    def get_queryset(self):
        qs = Actualite.objects.filter(
            statut=Actualite.Statut.PUBLIE
        ).order_by("-epinglee", "-created_at")
        q = self.request.GET.get("q", "").strip()
        categorie = self.request.GET.get("categorie", "")
        if categorie in Actualite.Categorie.values:
            qs = qs.filter(categorie=categorie)
        self.sens_indisponible = False
        if q:
            if self.request.GET.get("sens"):
                scores = semantique.scores(q, qs)
                if scores is not None:
                    ids = sorted(scores, key=scores.get, reverse=True)
                    ordre = {pk: i for i, pk in enumerate(ids)}
                    return sorted(qs.filter(pk__in=ids), key=lambda a: ordre[a.pk])
                self.sens_indisponible = True  # repli sur les mots-clés
            qs = qs.filter(Q(titre__icontains=q) | Q(description__icontains=q) | Q(mots_cles__icontains=q))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["params"] = self.request.GET
        context["categories"] = Actualite.Categorie.choices
        context["sens_indisponible"] = getattr(self, "sens_indisponible", False)
        return context


class ActualiteDetailView(LoginRequiredMixin, DetailView):
    template_name = "actualites/detail.html"
    context_object_name = "actualite"

    def get_queryset(self):
        # Un brouillon renvoie une 404 : il n'existe pas pour l'utilisateur
        return Actualite.objects.filter(statut=Actualite.Statut.PUBLIE)


# ---------- Interface administrateur ----------

class GestionListView(AdminRequiredMixin, ListView):
    template_name = "actualites/gestion_liste.html"
    context_object_name = "actualites"
    paginate_by = 10

    def get_queryset(self):
        qs = Actualite.objects.all()
        q = self.request.GET.get("q", "").strip()
        statut = self.request.GET.get("statut", "")
        categorie = self.request.GET.get("categorie", "")
        if q:
            qs = qs.filter(Q(titre__icontains=q) | Q(description__icontains=q) | Q(mots_cles__icontains=q))
        if statut:
            qs = qs.filter(statut=statut)
        if categorie:
            qs = qs.filter(categorie=categorie)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["params"] = self.request.GET
        context["statuts"] = Actualite.Statut.choices
        context["categories"] = Actualite.Categorie.choices
        context["total"] = context["paginator"].count
        return context


class GestionCreateView(AdminRequiredMixin, CreateView):
    model = Actualite
    form_class = ActualiteForm
    template_name = "actualites/gestion_form.html"
    success_url = reverse_lazy("actualites:gestion_liste")

    def form_valid(self, form):
        form.instance._publie_par = self.request.user
        messages.success(self.request, "L'actualité a bien été créée.")
        return super().form_valid(form)


class GestionUpdateView(AdminRequiredMixin, UpdateView):
    model = Actualite
    form_class = ActualiteForm
    template_name = "actualites/gestion_form.html"
    success_url = reverse_lazy("actualites:gestion_liste")

    def form_valid(self, form):
        form.instance._publie_par = self.request.user
        messages.success(self.request, "L'actualité a bien été modifiée.")
        return super().form_valid(form)


class GestionDeleteView(AdminRequiredMixin, DeleteView):
    model = Actualite
    template_name = "actualites/gestion_confirm_delete.html"
    success_url = reverse_lazy("actualites:gestion_liste")

    def form_valid(self, form):
        messages.success(self.request, "L'actualité a bien été supprimée.")
        return super().form_valid(form)

class GestionPublicationView(AdminRequiredMixin, View):
    """Bascule une actualité entre Publié et Brouillon (POST uniquement)."""

    http_method_names = ["post"]

    def post(self, request, pk):
        actualite = get_object_or_404(Actualite, pk=pk)
        if actualite.statut == Actualite.Statut.PUBLIE:
            actualite.statut = Actualite.Statut.BROUILLON
            actualite.epinglee = False  # un brouillon ne peut pas être épinglé
            messages.success(request, "L'actualité a été dépubliée.")
        else:
            actualite.statut = Actualite.Statut.PUBLIE
            messages.success(request, "L'actualité a été publiée.")
        actualite._publie_par = request.user
        actualite.save()
        return redirect("actualites:gestion_liste")

class GestionEpinglageView(AdminRequiredMixin, View):
    """Épingle ou désépingle une actualité publiée (POST uniquement)."""

    http_method_names = ["post"]

    def post(self, request, pk):
        actualite = get_object_or_404(Actualite, pk=pk)
        if actualite.statut != Actualite.Statut.PUBLIE:
            messages.error(request, "Seule une actualité publiée peut être épinglée.")
        elif actualite.epinglee:
            actualite.epinglee = False
            actualite.save()
            messages.success(request, "L'actualité n'est plus épinglée.")
        else:
            actualite.epinglee = True
            actualite.save()
            messages.success(request, "L'actualité est épinglée sur la page d'accueil.")
        return redirect("actualites:gestion_liste")

class GestionSuggestionView(AdminRequiredMixin, View):
    """Renvoie des mots-clés et une catégorie suggérés (POST uniquement, réservé aux administrateurs)."""

    http_method_names = ["post"]

    def post(self, request):
        titre = request.POST.get("titre", "").strip()
        description = request.POST.get("description", "").strip()
        if len(titre) + len(description) < 20:
            return JsonResponse({"disponible": True, "mots_cles": [], "categorie": None,
                                 "message": "Saisissez d'abord un titre et une description."})
        resultat = suggestions.proposer(titre, description)
        if resultat is None:
            return JsonResponse({"disponible": False})
        return JsonResponse({"disponible": True, **resultat})