from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from users.compte_forms import ProfilForm
from users.models import User
from users.permissions import admin_required

from .export import chronologique, fiche_pdf, fiche_png, periode
from .extraction import ExtractionErreur, analyser, extraire_texte, fusionner
from .forms import ExperienceFormSet, FicheForm, FormationFormSet, ImportCvForm, ProjetFormSet, lignes
from .models import FicheProfil
from .referentiel import DOMAINES, TYPES_EXPERIENCE

SESSION_IMPORT = "profil_import"
SESSION_IMPORT_NOM = "profil_import_nom"
TYPES_CONTENU = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}
SECTIONS = [
    ("identite", "Identité"),
    ("domaines", "Domaines"),
    ("formations", "Parcours académique"),
    ("experiences", "Expériences"),
    ("projets", "Projets"),
    ("competences", "Compétences"),
    ("interets", "Intérêts et apprentissage"),
    ("objectifs", "Objectifs"),
]


def utilisateur_simple(vue):
    @wraps(vue)
    @login_required
    def enveloppe(request, *args, **kwargs):
        if request.user.is_admin:
            raise PermissionDenied("La fiche profil est réservée aux utilisateurs.")
        return vue(request, *args, **kwargs)

    return enveloppe


def _fiche(user):
    return FicheProfil.objects.get_or_create(utilisateur=user)[0]


def _nom_fichier(user, extension):
    return f"fiche-profil-{slugify(user.get_full_name()) or user.pk}.{extension}"


def _contexte_fiche(fiche):
    types = dict(TYPES_EXPERIENCE)
    return {
        "fiche": fiche, "personne": fiche.utilisateur,
        "experiences": [{**e, "periode": periode(e), "type_libelle": types.get(e.get("type_contrat"), "")}
                        for e in chronologique(fiche.experiences)],
        "formations": [{**f, "periode": periode(f)} for f in chronologique(fiche.formations)],
        "projets": [{**p, "periode": periode(p)} for p in chronologique(fiche.projets)],
        "manquants": fiche.manquants, "pourcentage": fiche.pourcentage,
    }


def _reponse_document(fiche):
    if not fiche.cv_fichier:
        raise Http404("Aucun CV importé.")
    extension = fiche.cv_fichier.name.rsplit(".", 1)[-1].lower()
    try:
        flux = fiche.cv_fichier.open("rb")
    except FileNotFoundError as exc:
        raise Http404("Fichier introuvable.") from exc
    reponse = FileResponse(flux, content_type=TYPES_CONTENU.get(extension, "application/octet-stream"),
                           filename=fiche.cv_nom_original or f"cv.{extension}")
    reponse["X-Content-Type-Options"] = "nosniff"
    return reponse


def _reponse_export(fiche, extension):
    contenu = fiche_pdf(fiche) if extension == "pdf" else fiche_png(fiche)
    reponse = HttpResponse(contenu, content_type="application/pdf" if extension == "pdf" else "image/png")
    reponse["Content-Disposition"] = f'attachment; filename="{_nom_fichier(fiche.utilisateur, extension)}"'
    return reponse


@utilisateur_simple
def fiche(request):
    return render(request, "profils/fiche.html", _contexte_fiche(_fiche(request.user)))


@utilisateur_simple
def modifier(request):
    user = request.user
    fiche = _fiche(user)
    importe = request.session.get(SESSION_IMPORT)
    if request.method == "POST":
        compte = ProfilForm(request.POST, request.FILES, instance=user, prefix="compte")
        form = FicheForm(request.POST, instance=fiche)
        formations = FormationFormSet(request.POST, prefix="formations")
        experiences = ExperienceFormSet(request.POST, prefix="experiences")
        projets = ProjetFormSet(request.POST, prefix="projets")
        valides = [f.is_valid() for f in (compte, form, formations, experiences, projets)]
        if all(valides):
            compte.save()
            fiche = form.save(commit=False)
            fiche.formations = lignes(formations)
            fiche.experiences = lignes(experiences)
            fiche.projets = lignes(projets)
            fiche.save()
            request.session.pop(SESSION_IMPORT, None)
            request.session.pop(SESSION_IMPORT_NOM, None)
            messages.success(request, "Votre fiche profil a été enregistrée.")
            return redirect("profils:fiche")
        user.refresh_from_db()
        messages.error(request, "Certaines informations sont à corriger.")
    else:
        valeurs = importe or {}
        compte = ProfilForm(instance=user, prefix="compte")
        form = FicheForm(instance=fiche, initial={k: v for k, v in valeurs.items()
                                                  if k in FicheForm._meta.fields})
        formations = FormationFormSet(prefix="formations", initial=valeurs.get("formations", fiche.formations))
        experiences = ExperienceFormSet(prefix="experiences", initial=valeurs.get("experiences", fiche.experiences))
        projets = ProjetFormSet(prefix="projets", initial=valeurs.get("projets", fiche.projets))
    return render(request, "profils/formulaire.html", {
        "fiche": fiche, "compte": compte, "form": form, "formations": formations, "experiences": experiences,
        "projets": projets, "sections": SECTIONS, "domaines": list(DOMAINES), "importe": bool(importe),
        "import_nom": request.session.get(SESSION_IMPORT_NOM, ""),
    })


@utilisateur_simple
def importer(request):
    fiche = _fiche(request.user)
    form = ImportCvForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        fichier = form.cleaned_data["fichier"]
        contenu = fichier.read()
        try:
            texte, methode = extraire_texte(contenu, fichier.format_cv)
        except ExtractionErreur as erreur:
            form.add_error("fichier", str(erreur))
        else:
            extrait = analyser(texte)
            if fiche.cv_fichier:
                fiche.cv_fichier.delete(save=False)
            fiche.cv_fichier.save(f"cv.{fichier.format_cv}", ContentFile(contenu), save=False)
            fiche.cv_nom_original = fichier.name[:255]
            fiche.cv_importe_le = timezone.now()
            fiche.cv_methode = methode
            fiche.cv_texte = texte[:20000]
            fiche.save()
            request.session[SESSION_IMPORT] = fusionner(fiche, extrait)
            request.session[SESSION_IMPORT_NOM] = fiche.cv_nom_original
            trouves = sum(1 for v in extrait.values() if v)
            if trouves:
                messages.success(request, f"{fiche.cv_nom_original} analysé : vérifiez et complétez les informations.")
            else:
                messages.warning(request, "Aucune information n'a pu être reconnue dans ce document.")
            return redirect("profils:modifier")
    return render(request, "profils/importer.html", {"fiche": fiche, "form": form})


@require_POST
@utilisateur_simple
def annuler_import(request):
    request.session.pop(SESSION_IMPORT, None)
    request.session.pop(SESSION_IMPORT_NOM, None)
    return redirect("profils:modifier")


@utilisateur_simple
def document(request):
    return _reponse_document(_fiche(request.user))


@require_POST
@utilisateur_simple
def supprimer_document(request):
    fiche = _fiche(request.user)
    if fiche.cv_fichier:
        fiche.cv_fichier.delete(save=False)
    fiche.cv_fichier = ""
    fiche.cv_nom_original = ""
    fiche.cv_importe_le = None
    fiche.cv_methode = ""
    fiche.cv_texte = ""
    fiche.save()
    messages.success(request, "Le CV importé a été supprimé.")
    return redirect("profils:fiche")


@utilisateur_simple
def telecharger_pdf(request):
    return _reponse_export(_fiche(request.user), "pdf")


@utilisateur_simple
def telecharger_image(request):
    return _reponse_export(_fiche(request.user), "png")


def _fiche_de(pk):
    personne = get_object_or_404(User, pk=pk, role=User.Role.UTILISATEUR)
    return FicheProfil.objects.filter(utilisateur=personne).first() or FicheProfil(utilisateur=personne)


@admin_required
def admin_fiche(request, pk):
    return render(request, "profils/fiche.html", {**_contexte_fiche(_fiche_de(pk)), "vue_admin": True})


@admin_required
def admin_document(request, pk):
    return _reponse_document(_fiche_de(pk))


@admin_required
def admin_pdf(request, pk):
    return _reponse_export(_fiche_de(pk), "pdf")


@admin_required
def admin_image(request, pk):
    return _reponse_export(_fiche_de(pk), "png")
