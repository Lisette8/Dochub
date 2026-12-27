"""Pages "Événements" de l'interface DocHub.

Partie commune (tout utilisateur connecté) :
- liste            : calendrier du mois (vue "Mois", par défaut) ou liste complète
                     (vue "Liste"), recherche et filtres (recherche.py), panneau "À venir" (US-13, EV-03).
- suggestions      : recherche instantanée (JSON) pour la barre de recherche.
- detail           : fiche complète d'un événement (US-13).
- inscription      : inscription d'un Utilisateur, ou liste d'attente si complet (EV-02, EV-07).
- desinscription   : annulation de son inscription ou de sa place en attente (EV-02, EV-07).
- confirmer_place / refuser_place : réponse à une place proposée (EV-07).
- mes_inscriptions : inscriptions à venir et passées de l'utilisateur (EV-02).
- notifications    : notifications in-app (EV-04).
- avis_enregistrer / avis_supprimer : avis et note après l'événement (EV-11).

Partie administration (rôle Administrateur uniquement) :
- gestion          : tableau de tous les événements, avec statistiques (US-12).
- creer / modifier : création et modification, en brouillon ou publié (EV-01).
- publier / annuler / retablir : changements de statut, inscrits prévenus (EV-01, EV-04).
- supprimer        : suppression avec confirmation, inscrits prévenus.
- participants     : liste filtrable, liste d'attente + export CSV / Excel / PDF (EV-05, EV-07).
- presence         : marquer un participant présent / absent.
- retirer          : retirer un participant d'un événement.

L'administrateur organise les événements : il ne peut pas s'y inscrire,
mais il voit le nombre et le détail des participants de chaque événement.
"""

import calendar
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from defis.creation import CreationDefis
from detecteur import service as detecteur
from detecteur.models import AnalyseInscription, EvaluationParticipant, TentativeInscription
from users.permissions import admin_required

from . import avis as avis_service
from . import agenda, creneaux, geocodage, inscriptions, recherche, recommandation, semantique, services, visio
from .forms import DUREES_CRENEAU, AnnulationForm, AvisForm, CreneauForm, EvenementForm
from .models import Evenement, Notification, Participation, avec_nb_inscrits, avec_notes
from .templatetags.evenements_extras import couleur

logger = logging.getLogger(__name__)

NB_PAR_JOUR = 2          # étiquettes affichées par case du calendrier
NB_AUTRES = 3            # "Autres événements à venir" sur la page détail
NB_NOTIFICATIONS = 50    # notifications affichées

NOMS_MOIS = [
    "Janvier", "Février", "Mars", "Avril", "Mai", "Juin",
    "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre",
]
JOURS_SEMAINE = ["LUN", "MAR", "MER", "JEU", "VEN", "SAM", "DIM"]

FILTRES_GESTION = {
    "tous": "Tous",
    "a_venir": "À venir",
    "passes": "Passés",
    "brouillons": "Brouillons",
    "annules": "Annulés",
}
FILTRES_PRESENCE = {"tous": "Tous", "presents": "Présents", "absents": "Non pointés"}

MSG_ADMIN_INSCRIPTION = (
    "En tant qu'administrateur, vous organisez les événements : "
    "vous ne pouvez pas vous y inscrire."
)
S = Participation.Statut


# ----------------------------------------------------------------------
# Outils
# ----------------------------------------------------------------------
def _evenements():
    """Événements avec leur nombre d'inscrits, calculé en une seule requête SQL."""
    return avec_nb_inscrits(Evenement.objects.all())


def _evenements_visibles(user):
    """EV-01 : un Utilisateur ne voit jamais les brouillons ; l'administrateur voit tout."""
    qs = _evenements()
    if not user.is_admin:
        qs = qs.exclude(statut=Evenement.Statut.BROUILLON)
    return qs


def _ids_inscrits(user):
    """Identifiants des événements auxquels l'utilisateur est inscrit (confirmé)."""
    return set(
        Participation.objects.filter(utilisateur=user, statut=S.CONFIRMEE)
        .values_list("evenement_id", flat=True)
    )


def _mes_participations(user):
    """{id_evenement: participation} des participations actives de l'utilisateur
    (inscrit, liste d'attente, place proposée)."""
    if user.is_admin:
        return {}
    return {
        p.evenement_id: p
        for p in Participation.objects.filter(utilisateur=user).exclude(statut=S.ANNULEE)
    }


def _participants(evenement):
    """Inscrits confirmés d'un événement, avec leur compte utilisateur (une requête)."""
    return (evenement.participations.filter(statut=S.CONFIRMEE)
            .select_related("utilisateur").order_by("date_inscription", "pk"))


def _liste_attente(evenement):
    """Places proposées puis liste d'attente, dans l'ordre d'arrivée."""
    return (evenement.participations.filter(statut__in=[S.PROPOSEE, S.LISTE_ATTENTE])
            .select_related("utilisateur").order_by("date_inscription", "pk"))


def _categorie_demandee(request):
    """Lit ?categorie=CODE ; renvoie le code s'il existe, sinon ""."""
    valeur = request.GET.get("categorie", "")
    return valeur if valeur in Evenement.Categorie.values else ""


def _mois_demande(request):
    """Lit ?mois=AAAA-MM ; renvoie (année, mois). Valeur absente ou invalide : mois courant."""
    aujourd_hui = timezone.localdate()
    valeur = request.GET.get("mois", "")
    try:
        annee, mois = (int(x) for x in valeur.split("-"))
        if 1900 <= annee <= 2100 and 1 <= mois <= 12:
            return annee, mois
    except ValueError:
        pass
    return aujourd_hui.year, aujourd_hui.month


def _decaler_mois(annee, mois, delta):
    """Ajoute delta mois (positif ou négatif) à (année, mois)."""
    index = annee * 12 + (mois - 1) + delta
    return index // 12, index % 12 + 1


def _debut_mois(annee, mois):
    """Premier jour du mois à 00:00, dans le fuseau du projet (Africa/Tunis)."""
    return timezone.make_aware(datetime(annee, mois, 1))


def _construire_calendrier(annee, mois, evenements):
    """Semaines du mois (lundi -> dimanche) avec les événements de chaque jour."""
    par_jour = {}
    for evt in evenements:
        jour = timezone.localtime(evt.date_evenement).date()
        par_jour.setdefault(jour, []).append(evt)

    aujourd_hui = timezone.localdate()
    semaines = []
    for semaine in calendar.Calendar(firstweekday=0).monthdatescalendar(annee, mois):
        jours = []
        for index, jour in enumerate(semaine):
            evts_du_jour = par_jour.get(jour, []) if jour.month == mois else []
            jours.append({
                "date": jour,
                "dans_le_mois": jour.month == mois,
                "aujourd_hui": jour == aujourd_hui,
                "fin_de_semaine": index >= 5,       # SAM / DIM : aperçu ouvert vers la gauche
                "evenements": evts_du_jour[:NB_PAR_JOUR],
                "en_plus": max(len(evts_du_jour) - NB_PAR_JOUR, 0),
            })
        semaines.append(jours)
    return semaines


def _url_retour(request, defaut):
    """Page où revenir après une action : le champ "next" s'il est sûr, sinon `defaut`."""
    suivant = request.POST.get("next") or request.GET.get("next") or ""
    if suivant and url_has_allowed_host_and_scheme(
        suivant, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return suivant
    return defaut


def _categories(categorie_active):
    return [
        {"code": code, "libelle": libelle, "css": f"cat-{code.lower()}", "active": code == categorie_active}
        for code, libelle in Evenement.Categorie.choices
    ]


# ----------------------------------------------------------------------
# Pages communes
# ----------------------------------------------------------------------
VUES = ("liste", "mois", "carte")
PAR_PAGE = 9


@login_required
def liste(request):
    services.declencher_rappels_si_necessaire()
    inscriptions.expirer_propositions()

    user = request.user
    vue = request.GET.get("vue")
    if vue not in VUES:
        vue = "mois" if request.GET.get("mois") else "liste"
    annee, mois = _mois_demande(request)
    aujourd_hui = timezone.localdate()
    maintenant = timezone.now()
    params = request.GET
    r = recherche.Recherche(request)

    visibles = _evenements_visibles(user)
    filtres_sans_categorie = r.filtrer(visibles, user, avec_categories=False)

    # Portée affichée : le mois du calendrier, ou toute la liste
    if vue == "mois":
        debut = _debut_mois(annee, mois)
        fin = _debut_mois(*_decaler_mois(annee, mois, 1))
        portee = filtres_sans_categorie.filter(date_evenement__gte=debut, date_evenement__lt=fin)
    else:
        portee = filtres_sans_categorie
    portee = r.filtrer_places(portee)

    # Puces de catégories (compteurs = ce qui est affiché, sans tenir compte des catégories cochées)
    autres_libelles = (visibles.filter(categorie=Evenement.Categorie.AUTRE)
                       .values_list("categorie_autre", flat=True))
    cats_defaut, cats_perso = recherche.facettes_categories(r, params, portee, list(autres_libelles))
    if r.categories or r.perso:
        ids = set(filtres_sans_categorie.filter(r.condition_categories()).values_list("pk", flat=True))
        evenements = [e for e in portee if e.pk in ids]
    else:
        evenements = portee

    # Nombre total de résultats (toutes dates confondues) quand une recherche est active
    nb_resultats = None
    if r.nb_actifs:
        nb_resultats = len(r.filtrer_places(r.filtrer(visibles, user)))

    # Panneau de droite : prochains événements, avec les mêmes filtres (sauf la période)
    a_venir = r.filtrer_places(
        r.filtrer(visibles, user, avec_periode=False)
        .filter(date_evenement__gte=maintenant).exclude(statut=Evenement.Statut.ANNULE)
        .order_by("date_evenement")
    )

    # Paramètres de la page sans "participants" : liens "Voir les participants"
    sans_participants = params.copy()
    sans_participants.pop("participants", None)
    recherche_query = recherche.parametres_recherche(params)

    context = {
        "vue": vue,
        "mois_param": "%04d-%02d" % (annee, mois),
        "mois_titre": f"{NOMS_MOIS[mois - 1]} {annee}",
        "mois_precedent": "%04d-%02d" % _decaler_mois(annee, mois, -1),
        "mois_suivant": "%04d-%02d" % _decaler_mois(annee, mois, 1),
        "mois_courant": aujourd_hui.strftime("%Y-%m"),
        "est_mois_courant": (annee, mois) == (aujourd_hui.year, aujourd_hui.month),
        "a_venir": a_venir,
        "inscrits": set() if user.is_admin else _ids_inscrits(user),
        "mes_participations": _mes_participations(user),
        "page_courante": request.get_full_path(),
        "base_query": sans_participants.urlencode(),
        "selection": None,
        # Recherche et filtres
        "r": r,
        "rq": f"&{recherche_query}" if recherche_query else "",
        "categories": cats_defaut,
        "categories_perso": cats_perso,
        "periodes": recherche.facette(params, "periode", recherche.PERIODES, r.periode),
        "modes": recherche.facette(params, "mode", [("", "Tous")] + list(Evenement.Mode.choices),
                                   r.mode, recherche.ICONES_MODE),
        "places": recherche.facette(params, "places", recherche.PLACES, r.places),
        "statuts": recherche.facette(params, "statut", recherche.STATUTS, r.statut) if user.is_admin else [],
        "tris": recherche.TRIS if r.q else recherche.TRIS[1:],
        "filtres_actifs": recherche.filtres_actifs(r, params),
        "url_mes": recherche.query(params, mes=None if r.mes else "1"),
        "favoris": set() if user.is_admin else recommandation.ids_favoris(user),
        "url_favoris": recherche.query(params, favoris=None if r.favoris else "1"),
        "url_dispo": recherche.query(params, places=None if r.places == "dispo" else "dispo"),
        "filtres_avances": r.places in ("presque", "complet") or bool(r.statut),
        "url_effacer": recherche.query(params, retirer=recherche.PARAMETRES),
        "nb_resultats": nb_resultats,
        "nb_affiches": len(evenements),
        "url_toutes_categories": recherche.query(params, retirer=("categorie", "perso")),
        # Champs cachés des formulaires (recherche / tri) : gardent les autres filtres
        "champs_recherche": [(cle, valeur) for cle in params for valeur in params.getlist(cle)
                             if cle not in ("q", "participants", "filtre")],
        "champs_tri": [(cle, valeur) for cle in params for valeur in params.getlist(cle)
                       if cle not in ("tri", "participants", "filtre")],
    }

    publies_a_venir = _evenements().filter(statut=Evenement.Statut.PUBLIE, date_evenement__gte=maintenant)
    context["bandeau"] = {"nb_a_venir": publies_a_venir.count()}
    if user.is_admin:
        context["bandeau"]["prochain_evenement"] = publies_a_venir.order_by("date_evenement").first()
    else:
        mes_futures = (Participation.objects.filter(utilisateur=user, statut=S.CONFIRMEE,
                                                    evenement__statut=Evenement.Statut.PUBLIE,
                                                    evenement__date_evenement__gte=maintenant)
                       .select_related("evenement").order_by("evenement__date_evenement"))
        context["bandeau"]["nb_inscriptions"] = mes_futures.count()
        context["bandeau"]["prochaine_participation"] = mes_futures.first()

    # Administrateur : participants de l'événement choisi (?participants=<id>)
    if user.is_admin:
        try:
            id_selection = int(request.GET.get("participants", ""))
        except ValueError:
            id_selection = None
        if id_selection:
            selection = _evenements().filter(pk=id_selection).first()
            if selection:
                context["selection"] = selection
                context["participants"] = _participants(selection)

    if vue == "mois":
        evenements = list(evenements)
        context.update({
            "jours_semaine": JOURS_SEMAINE,
            "semaines": _construire_calendrier(annee, mois, evenements),
            "evenement_choisi": _evenement_choisi(request, evenements, context["inscrits"], maintenant),
        })
    else:
        context["evenements"] = r.trier(evenements)
        context["par_pertinence"] = r.tri == "pertinence" and bool(r.semantique)
        if vue == "liste":
            page = Paginator(context["evenements"], PAR_PAGE).get_page(request.GET.get("page"))
            sans_page = params.copy()
            sans_page.pop("page", None)
            sans_page.pop("participants", None)
            context["page"] = page
            context["query_sans_page"] = sans_page.urlencode()
        if vue == "carte":
            context["points_carte"] = _points_carte(context["evenements"])
            context["carte_centre"] = settings.EVENEMENTS_CARTE_CENTRE

    return render(request, "evenements/liste.html", context)


def _evenement_choisi(request, evenements, inscrits, maintenant):
    try:
        choix = int(request.GET.get("evt", ""))
    except ValueError:
        choix = None
    for e in evenements:
        if e.pk == choix:
            return e
    futurs = sorted((e for e in evenements if e.date_evenement and e.date_evenement >= maintenant and not e.est_annule),
                    key=lambda e: e.date_evenement)
    for e in futurs:
        if e.pk in inscrits:
            return e
    if futurs:
        return futurs[0]
    return evenements[0] if evenements else None


def _points_carte(evenements):
    points = []
    for e in evenements:
        if not e.a_du_presentiel or e.est_annule or e.latitude is None or e.longitude is None:
            continue
        date_locale = timezone.localtime(e.date_evenement) if e.date_evenement else None
        points.append({
            "id": e.pk,
            "titre": e.titre,
            "lat": float(e.latitude),
            "lng": float(e.longitude),
            "lieu": e.lieu,
            "categorie": e.categorie_libelle,
            "css": couleur(e),
            "date": date_locale.strftime("%d/%m/%Y · %H:%M") if date_locale else "Date à définir",
            "passe": not e.est_a_venir,
            "url": reverse("evenements:detail", args=[e.pk]),
        })
    return points


@login_required
def suggestions(request):
    """Recherche instantanée : les 6 premiers événements correspondant à ?q=… (JSON)."""
    texte = recherche.normaliser_libelle(request.GET.get("q", ""))
    if len(texte) < 2:
        return JsonResponse({"resultats": []})
    r = recherche.Recherche(request)
    r.q = texte
    qs = r.filtrer(_evenements_visibles(request.user), request.user,
                   avec_categories=False, avec_periode=False)
    maintenant = timezone.now()
    # À venir d'abord (du plus proche au plus lointain), puis les passés (du plus récent)
    evenements = sorted(
        qs.order_by("-date_evenement")[:200],
        key=lambda e: (-r.scores.get(e.pk, 0),
                       e.date_evenement is None,
                       e.date_evenement is not None and e.date_evenement < maintenant,
                       abs((e.date_evenement - maintenant).total_seconds()) if e.date_evenement else 0),
    )[:6]
    resultats = []
    for e in evenements:
        date_locale = timezone.localtime(e.date_evenement) if e.date_evenement else None
        resultats.append({
            "titre": e.titre,
            "url": reverse("evenements:detail", args=[e.pk]),
            "categorie": e.categorie_libelle,
            "css": couleur(e),
            "date": date_locale.strftime("%d/%m/%Y · %H:%M") if date_locale else "Date à définir",
            "lieu": e.lieu or "",
            "etat": e.etat,
        })
    return JsonResponse({"resultats": resultats})


@login_required
def detail(request, pk):
    inscriptions.expirer_propositions()
    evenement = get_object_or_404(
        _evenements_visibles(request.user).select_related("cree_par"), pk=pk
    )
    recommandation.enregistrer_consultation(request.user, evenement)
    autres_a_venir = (
        _evenements_visibles(request.user)
        .filter(date_evenement__gte=timezone.now(), statut=Evenement.Statut.PUBLIE)
        .exclude(pk=evenement.pk)[:NB_AUTRES]
    )
    est_admin = request.user.is_admin
    inscrits = set() if est_admin else _ids_inscrits(request.user)
    mes_participations = _mes_participations(request.user)
    ma_participation = mes_participations.get(evenement.pk)
    analyse_ia = (AnalyseInscription.objects.filter(participation=ma_participation).first()
                  if ma_participation is not None else None)
    avis = avis_service.contexte_fiche(evenement, request.user)
    if avis.get("peut_noter"):
        mon_avis = avis["mon_avis"]
        avis["form"] = AvisForm(initial={
            "note": mon_avis.note if mon_avis else None,
            "commentaire": mon_avis.commentaire if mon_avis else "",
        })
    return render(request, "evenements/detail.html", {
        "evenement": evenement,
        "autres_a_venir": autres_a_venir,
        "inscrits": inscrits,
        "mes_participations": mes_participations,
        "ma_participation": ma_participation,
        "analyse_ia": analyse_ia if analyse_ia and analyse_ia.question_visible else None,
        "fiche_profil_vide": not est_admin and getattr(detecteur.fiche_de(request.user), "est_vide", True),
        "est_inscrit": evenement.pk in inscrits,
        "favoris": set() if est_admin else recommandation.ids_favoris(request.user),
        "participants": _participants(evenement) if est_admin else None,
        "mois_param": (timezone.localtime(evenement.date_evenement).strftime("%Y-%m")
                       if evenement.date_evenement else timezone.localdate().strftime("%Y-%m")),
        "page_courante": request.get_full_path(),
        "form_annulation": AnnulationForm() if est_admin else None,
        "avis": avis,
        "google_maps_cle": settings.GOOGLE_MAPS_API_KEY,
    })


def _rendre_recommandations(request, lignes, retour, vide, activite=False):
    sources = {l["source"] for l in lignes} if activite else set()
    if "activite" in sources:
        origine = "D'après votre activité"
    elif "fiche" in sources:
        origine = "D'après votre fiche profil"
    else:
        origine = "Sélection générale" if activite and lignes else ""
    est_admin = request.user.is_admin
    return render(request, "evenements/_recommandations.html", {
        "lignes": lignes,
        "origine": origine,
        "vide": vide,
        "page_courante": retour,
        "inscrits": set(),
        "mes_participations": {},
        "favoris": set() if est_admin else recommandation.ids_favoris(request.user),
    })


@login_required
def pour_vous(request):
    if request.user.is_admin:
        raise PermissionDenied("Les recommandations sont réservées aux utilisateurs.")
    try:
        lignes = recommandation.pour_vous(request.user)
    except Exception:
        logger.exception("Recommandations indisponibles.")
        return HttpResponse(status=503)
    return _rendre_recommandations(
        request, lignes, reverse("users:dashboard"), "Aucun événement à recommander pour le moment.", activite=True,
    )


@login_required
def similaires(request, pk):
    evenement = get_object_or_404(_evenements_visibles(request.user), pk=pk)
    try:
        lignes = recommandation.similaires(evenement, request.user)
    except Exception:
        logger.exception("Événements similaires indisponibles.")
        return HttpResponse(status=503)
    return _rendre_recommandations(
        request, lignes, reverse("evenements:detail", args=[pk]), "Aucun événement similaire à venir.",
    )


@login_required
@require_POST
def favori(request, pk):
    if request.user.is_admin:
        raise PermissionDenied("Les favoris sont réservés aux utilisateurs.")
    evenement = get_object_or_404(_evenements_visibles(request.user), pk=pk)
    actif = recommandation.basculer_favori(request.user, evenement)
    if request.headers.get("X-Requested-With") == "fetch":
        return JsonResponse({"favori": actif})
    return redirect(_url_retour(request, reverse("evenements:detail", args=[pk])))


@login_required
def ics(request, pk):
    evenement = get_object_or_404(_evenements_visibles(request.user), pk=pk)
    if not evenement.date_evenement:
        raise Http404("Date de l'événement à définir.")
    url_fiche = request.build_absolute_uri(reverse("evenements:detail", args=[pk]))
    contenu = agenda.fichier_ics(evenement, url_fiche, request.get_host().split(":")[0])
    reponse = HttpResponse(contenu, content_type="text/calendar; charset=utf-8")
    reponse["Content-Disposition"] = f'attachment; filename="{agenda.nom_fichier(evenement)}"'
    return reponse


@login_required
def mes_inscriptions(request):
    """EV-02 : inscriptions de l'utilisateur, à venir puis passées."""
    if request.user.is_admin:
        return redirect("evenements:gestion")
    inscriptions.expirer_propositions()
    maintenant = timezone.now()
    participations = (
        Participation.objects.filter(utilisateur=request.user)
        .exclude(statut=S.ANNULEE)
        .exclude(evenement__statut=Evenement.Statut.BROUILLON)
        .select_related("evenement", "avis")
    )
    a_venir = list(participations.filter(evenement__date_evenement__gte=maintenant)
                   .order_by("evenement__date_evenement"))
    passees = list(participations.filter(evenement__date_evenement__lt=maintenant, statut=S.CONFIRMEE)
                   .order_by("-evenement__date_evenement"))
    annulees = [p for p in a_venir + passees if p.evenement.est_annule]
    dernieres_notifications = list(
        Notification.objects.filter(destinataire=request.user).select_related("evenement")[:5]
    )
    return render(request, "evenements/mes_inscriptions.html", {
        "a_venir_actives": [p for p in a_venir if not p.evenement.est_annule],
        "passees_actives": [p for p in passees if not p.evenement.est_annule],
        "annulees": annulees,
        "dernieres_notifications": dernieres_notifications,
        "nb_notifications_non_lues": Notification.objects.filter(destinataire=request.user, lue=False).count(),
        "a_venir": a_venir,
        "passees": passees,
        "nb_confirmees": sum(1 for p in a_venir if p.est_confirmee),
        "nb_attente": sum(1 for p in a_venir if not p.est_confirmee),
        "nb_presences": sum(1 for p in passees if p.present),
        "page_courante": request.get_full_path(),
        "inscrits": {p.evenement_id for p in a_venir if p.est_confirmee},
        "mes_participations": {p.evenement_id: p for p in a_venir},
    })


@login_required
def notifications(request):
    """EV-04 : notifications in-app de l'utilisateur connecté."""
    services.declencher_rappels_si_necessaire()
    inscriptions.expirer_propositions()
    liste_notifs = list(
        Notification.objects.filter(destinataire=request.user)
        .select_related("evenement")[:NB_NOTIFICATIONS]
    )
    return render(request, "evenements/notifications.html", {
        "notifications": liste_notifs,
        "nb_non_lues": sum(1 for n in liste_notifs if not n.lue),
        "prochains_rappels": (Participation.objects.filter(
            utilisateur=request.user, statut=S.CONFIRMEE, evenement__statut=Evenement.Statut.PUBLIE,
            evenement__date_evenement__gte=timezone.now())
            .select_related("evenement").order_by("evenement__date_evenement")[:3]),
    })


@login_required
@require_POST
def notifications_tout_lire(request):
    nb = Notification.objects.filter(destinataire=request.user, lue=False).update(lue=True)
    if nb:
        messages.success(request, f"{nb} notification{'s' if nb > 1 else ''} marquée{'s' if nb > 1 else ''} comme lue{'s' if nb > 1 else ''}.")
    return redirect("evenements:notifications")


@login_required
@require_POST
def notification_ouvrir(request, pk):
    """Marque la notification comme lue puis ouvre l'événement concerné (s'il existe encore)."""
    notif = get_object_or_404(Notification, pk=pk, destinataire=request.user)
    if not notif.lue:
        notif.lue = True
        notif.save(update_fields=["lue"])
    if notif.evenement_id and _evenements_visibles(request.user).filter(pk=notif.evenement_id).exists():
        url = reverse("evenements:detail", args=[notif.evenement_id])
        if notif.type == Notification.Type.AVIS_DEMANDE:
            url += "#avis"   # EV-11 : ouvre directement le bloc d'avis
        return redirect(url)
    return redirect("evenements:notifications")


# ----------------------------------------------------------------------
# Inscriptions et liste d'attente (Utilisateur, POST uniquement) — EV-02 / EV-07
# La logique métier est dans inscriptions.py.
# ----------------------------------------------------------------------
def _ordinal(n):
    return "1re" if n == 1 else f"{n}e"


@require_POST
def inscription(request, pk):
    """Inscrit l'utilisateur connecté, ou le place en liste d'attente si c'est complet."""
    if not request.user.is_authenticated:
        return redirect_to_login(reverse("evenements:detail", args=[pk]))
    retour = _url_retour(request, reverse("evenements:detail", args=[pk]))
    try:
        participation = inscriptions.inscrire(pk, request.user)
    except Evenement.DoesNotExist:
        raise Http404("Événement introuvable.")
    except inscriptions.InscriptionImpossible as erreur:
        detecteur.enregistrer_tentative(request, pk, TentativeInscription.Action.INSCRIPTION, False, str(erreur))
        messages.error(request, str(erreur))
        return redirect(retour)
    detecteur.enregistrer_tentative(request, pk, TentativeInscription.Action.INSCRIPTION)
    detecteur.apres_inscription(participation)

    titre = participation.evenement.titre
    if participation.est_confirmee:
        messages.success(request, f"Inscription confirmée à « {titre} ».", extra_tags="notif")
    else:
        messages.info(
            request,
            f"« {titre} » est complet : vous êtes {_ordinal(participation.position_attente)} sur la "
            "liste d'attente. Vous serez prévenu si une place se libère.",
            extra_tags="notif",
        )
    return redirect(retour)


@require_POST
def desinscription(request, pk):
    """Annule l'inscription, la place en liste d'attente ou la place proposée."""
    if not request.user.is_authenticated:
        return redirect_to_login(reverse("evenements:detail", args=[pk]))
    evenement = get_object_or_404(Evenement, pk=pk)
    retour = _url_retour(request, reverse("evenements:detail", args=[evenement.pk]))
    try:
        ancien = inscriptions.desinscrire(evenement.pk, request.user)
    except inscriptions.InscriptionImpossible as erreur:
        detecteur.enregistrer_tentative(request, evenement.pk, TentativeInscription.Action.DESINSCRIPTION, False, str(erreur))
        messages.error(request, str(erreur))
        return redirect(retour)
    detecteur.enregistrer_tentative(request, evenement.pk, TentativeInscription.Action.DESINSCRIPTION, ancien is not None,
                                    "" if ancien is not None else "Aucune inscription à annuler")

    if ancien is None:
        messages.error(request, "Vous n'étiez pas inscrit à cet événement.")
    elif ancien == S.LISTE_ATTENTE:
        messages.success(request, f"Vous avez quitté la liste d'attente de « {evenement.titre} ».", extra_tags="notif")
    elif ancien == S.PROPOSEE:
        messages.success(request, f"Place refusée : elle est proposée à la personne suivante.", extra_tags="notif")
    else:
        messages.success(request, f"Votre inscription à « {evenement.titre} » a été annulée.", extra_tags="notif")
    return redirect(retour)


@require_POST
def confirmer_place(request, pk):
    """EV-07 : la personne accepte la place qui lui est proposée."""
    if not request.user.is_authenticated:
        return redirect_to_login(reverse("evenements:detail", args=[pk]))
    retour = _url_retour(request, reverse("evenements:detail", args=[pk]))
    inscriptions.expirer_propositions()
    try:
        participation = inscriptions.confirmer(pk, request.user)
    except Evenement.DoesNotExist:
        raise Http404("Événement introuvable.")
    except inscriptions.InscriptionImpossible as erreur:
        detecteur.enregistrer_tentative(request, pk, TentativeInscription.Action.CONFIRMATION, False, str(erreur))
        messages.error(request, str(erreur))
        return redirect(retour)
    detecteur.enregistrer_tentative(request, pk, TentativeInscription.Action.CONFIRMATION)
    messages.success(request, f"Place confirmée : vous êtes inscrit à « {participation.evenement.titre} ».",
                     extra_tags="notif")
    return redirect(retour)


@require_POST
def refuser_place(request, pk):
    """EV-07 : la personne refuse la place proposée (elle passe au suivant)."""
    return desinscription(request, pk)


# ----------------------------------------------------------------------
# Avis et note après l'événement (Utilisateur présent, POST uniquement) — EV-11
# La logique métier est dans avis.py.
# ----------------------------------------------------------------------
@require_POST
def avis_enregistrer(request, pk):
    """Crée l'avis de l'utilisateur, ou modifie celui qu'il a déjà donné (7 jours)."""
    if not request.user.is_authenticated:
        return redirect_to_login(reverse("evenements:detail", args=[pk]))
    retour = reverse("evenements:detail", args=[pk]) + "#avis"
    form = AvisForm(request.POST)
    if not form.is_valid():
        messages.error(request, form.premiere_erreur())
        return redirect(retour)
    try:
        _, cree = avis_service.enregistrer_avis(
            pk, request.user, form.cleaned_data["note"], form.cleaned_data["commentaire"],
        )
    except Evenement.DoesNotExist:
        raise Http404("Événement introuvable.")
    except avis_service.AvisImpossible as erreur:
        messages.error(request, str(erreur))
        return redirect(retour)
    messages.success(request, "Merci, votre avis est enregistré." if cree else "Votre avis a été modifié.")
    return redirect(retour)


@require_POST
def avis_supprimer(request, pk):
    """Supprime l'avis de l'utilisateur (pendant les 7 jours qui suivent sa création)."""
    if not request.user.is_authenticated:
        return redirect_to_login(reverse("evenements:detail", args=[pk]))
    retour = reverse("evenements:detail", args=[pk]) + "#avis"
    try:
        avis_service.supprimer_avis(pk, request.user)
    except Evenement.DoesNotExist:
        raise Http404("Événement introuvable.")
    except avis_service.AvisImpossible as erreur:
        messages.error(request, str(erreur))
        return redirect(retour)
    messages.success(request, "Votre avis a été supprimé.")
    return redirect(retour)


# ----------------------------------------------------------------------
# Administration (rôle Administrateur uniquement)
# ----------------------------------------------------------------------
@admin_required
def gestion(request):
    """Tableau de tous les événements avec leurs participants (CRUD : lecture)."""
    maintenant = timezone.now()
    filtre = request.GET.get("filtre", "tous")
    if filtre not in FILTRES_GESTION:
        filtre = "tous"
    recherche = request.GET.get("q", "").strip()
    categorie = _categorie_demandee(request)

    tous = avec_notes(_evenements())
    qs = tous
    if filtre == "a_venir":
        qs = qs.filter(date_evenement__gte=maintenant)
    elif filtre == "passes":
        qs = qs.filter(date_evenement__lt=maintenant).order_by("-date_evenement")
    elif filtre == "brouillons":
        qs = qs.filter(statut=Evenement.Statut.BROUILLON)
    elif filtre == "annules":
        qs = qs.filter(statut=Evenement.Statut.ANNULE)
    if categorie:
        qs = qs.filter(categorie=categorie)
    if recherche:
        qs = qs.filter(Q(titre__icontains=recherche) | Q(lieu__icontains=recherche))

    tri = request.GET.get("tri", "date")
    if tri not in TRIS_GESTION:
        tri = "date"
    evenements = _trier_gestion(list(qs), tri, filtre)
    page = Paginator(evenements, PAR_PAGE_GESTION).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    nb_total = Evenement.objects.count()
    nb_a_venir = Evenement.objects.filter(date_evenement__gte=maintenant).count()
    nb_passes = Evenement.objects.filter(date_evenement__lt=maintenant).count()
    nb_brouillons = Evenement.objects.filter(statut=Evenement.Statut.BROUILLON).count()
    nb_annules = Evenement.objects.filter(statut=Evenement.Statut.ANNULE).count()
    a_venir_publies = list(tous.filter(date_evenement__gte=maintenant, statut=Evenement.Statut.PUBLIE))

    return render(request, "evenements/gestion.html", {
        "evenements": page.object_list,
        "page": page,
        "query_sans_page": params.urlencode(),
        "filtre": filtre,
        "tri": tri,
        "tris": TRIS_GESTION.items(),
        "recherche": recherche,
        "categorie": categorie,
        "categories": _categories(categorie),
        "filtres": [
            {"code": "tous", "libelle": FILTRES_GESTION["tous"], "nombre": nb_total},
            {"code": "a_venir", "libelle": FILTRES_GESTION["a_venir"], "nombre": nb_a_venir},
            {"code": "passes", "libelle": FILTRES_GESTION["passes"], "nombre": nb_passes},
            {"code": "brouillons", "libelle": FILTRES_GESTION["brouillons"], "nombre": nb_brouillons},
            {"code": "annules", "libelle": FILTRES_GESTION["annules"], "nombre": nb_annules},
        ],
        "stats": {
            "total": nb_total,
            "a_venir": nb_a_venir,
            "inscriptions": Participation.objects.filter(statut=S.CONFIRMEE).count(),
            "en_attente": Participation.objects.filter(statut__in=[S.LISTE_ATTENTE, S.PROPOSEE]).count(),
            "complets": sum(1 for e in a_venir_publies if e.est_complet),
            "brouillons": nb_brouillons,
            "annules": nb_annules,
            "remplissage_moyen": _remplissage_moyen(a_venir_publies),
            "inscrits_a_venir": Participation.objects.filter(
                statut=S.CONFIRMEE, evenement__statut=Evenement.Statut.PUBLIE,
                evenement__date_evenement__gte=maintenant).count(),
        },
        "page_courante": request.get_full_path(),
    })


PAR_PAGE_GESTION = 10

TRIS_GESTION = {
    "date": "Date",
    "recent": "Plus récents",
    "remplissage": "Remplissage",
    "titre": "Titre (A → Z)",
}


def _trier_gestion(evenements, tri, filtre):
    if tri == "recent":
        return sorted(evenements, key=lambda e: e.date_evenement.timestamp() if e.date_evenement else 0, reverse=True)
    if tri == "remplissage":
        return sorted(evenements, key=lambda e: -(e.taux_remplissage or 0))
    if tri == "titre":
        return sorted(evenements, key=lambda e: recherche.sans_accents(e.titre))
    return evenements


def _remplissage_moyen(evenements):
    taux = [e.taux_remplissage for e in evenements if e.capacite]
    return round(sum(taux) / len(taux)) if taux else 0


def _statut_demande(request, evenement):
    """Bouton cliqué dans le formulaire : « brouillon » ou « publier »."""
    action = request.POST.get("action")
    if action == "brouillon":
        return Evenement.Statut.BROUILLON
    if action == "publier":
        return Evenement.Statut.PUBLIE
    return evenement.statut


@admin_required
def creer(request):
    """Création d'un événement depuis l'interface DocHub (EV-01)."""
    form = EvenementForm(request.POST or None, request.FILES or None, utilisateur=request.user)
    defis = CreationDefis(request)
    if request.method == "POST":
        form.instance.statut = _statut_demande(request, form.instance)
        if not (form.is_valid() and defis.est_valide()):
            defis.conserver()
        else:
            evenement = form.save(commit=False)
            evenement.cree_par = request.user
            evenement.save()
            form.save_m2m()
            defis.appliquer(evenement)
            services.notifier_collaboration(evenement, evenement.co_organisateurs.all(), request.user)
            geocodage.completer_position(evenement)
            semantique.indexer_en_arriere_plan(evenement.pk)
            if evenement.est_brouillon:
                messages.success(request, f"Brouillon « {evenement.titre} » enregistré : il n'est visible "
                                          "que par les administrateurs. Complétez-le puis publiez-le.")
            else:
                messages.success(request, f"L'événement « {evenement.titre} » a été créé et publié.")
            return redirect("evenements:detail", pk=evenement.pk)
    return render(request, "evenements/formulaire.html", {
        "form": form,
        "evenement": None,
        "maintenant": timezone.now(),
        "google_maps_cle": settings.GOOGLE_MAPS_API_KEY,
        "google_maps_map_id": settings.GOOGLE_MAPS_MAP_ID,
        "carte_centre": settings.EVENEMENTS_CARTE_CENTRE,
        "visio_api": visio.plateformes_configurees(),
        **_contexte_creneaux(),
        **defis.contexte(),
    })


@admin_required
def modifier(request, pk):
    """Modification d'un événement existant ; les inscrits sont prévenus des changements (EV-04)."""
    evenement = get_object_or_404(_evenements().select_related("cree_par"), pk=pk)
    avant = services.capturer(evenement)
    form = EvenementForm(request.POST or None, request.FILES or None, instance=evenement, utilisateur=request.user)
    if request.method == "POST":
        if evenement.est_brouillon and request.POST.get("action") == "publier":
            form.instance.statut = Evenement.Statut.PUBLIE
        if form.is_valid():
            deja = set(evenement.co_organisateurs.values_list("pk", flat=True))
            evenement = form.save()
            services.notifier_collaboration(
                evenement, evenement.co_organisateurs.exclude(pk__in=deja), request.user,
            )
            geocodage.completer_position(evenement)
            semantique.indexer_en_arriere_plan(evenement.pk)
            nb = services.apres_enregistrement(avant, evenement)
            # Capacité augmentée : les nouvelles places vont à la liste d'attente (EV-07)
            nb_proposees = inscriptions.remplir_places(evenement.pk)
            if nb_proposees:
                messages.info(request, f"{nb_proposees} place(s) proposée(s) à la liste d'attente.")
            if avant and avant["statut"] == Evenement.Statut.BROUILLON and evenement.est_publie:
                texte = f"L'événement « {evenement.titre} » a été publié."
            else:
                texte = f"L'événement « {evenement.titre} » a été modifié."
            if nb:
                texte += f" {nb} inscrit{'s' if nb > 1 else ''} {'ont' if nb > 1 else 'a'} été prévenu{'s' if nb > 1 else ''}."
            messages.success(request, texte)
            return redirect("evenements:detail", pk=evenement.pk)
    return render(request, "evenements/formulaire.html", {
        "form": form,
        "evenement": evenement,
        "maintenant": timezone.now(),
        "google_maps_cle": settings.GOOGLE_MAPS_API_KEY,
        "google_maps_map_id": settings.GOOGLE_MAPS_MAP_ID,
        "carte_centre": settings.EVENEMENTS_CARTE_CENTRE,
        "visio_api": visio.plateformes_configurees(),
        **_contexte_creneaux(),
    })


def _date_locale(valeur):
    try:
        date = datetime.strptime((valeur or "").strip(), "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return timezone.make_aware(date)


def _contexte_creneaux():
    du, au = CreneauForm.periode_initiale()
    return {"creneau_durees": DUREES_CRENEAU, "creneau_du": du, "creneau_au": au}


@admin_required
@require_POST
def suggerer_creneaux(request):
    evenement = None
    if request.POST.get("evenement"):
        try:
            evenement = Evenement.objects.filter(pk=int(request.POST["evenement"])).first()
        except ValueError:
            evenement = None
    projet = Evenement(pk=evenement.pk if evenement else None)
    form = CreneauForm(request.POST, instance=projet)
    if not form.is_valid():
        champs = [
            {"champ": nom, "libelle": form.fields[nom].label, "message": erreurs[0]}
            for nom, erreurs in form.errors.items()
        ]
        return JsonResponse({"ok": False, "champs": champs}, status=400)
    donnees = form.cleaned_data
    duree = timedelta(minutes=donnees["duree"])
    try:
        resultat = creneaux.suggerer(projet, duree, donnees["du"], donnees["au"])
    except Exception:
        logger.exception("Suggestion de créneaux indisponible.")
        return JsonResponse({"ok": False, "erreur": "Suggestions indisponibles pour le moment."}, status=503)
    lignes = []
    for c in resultat["creneaux"]:
        debut, fin = c["debut"], c["fin"]
        lignes.append({
            "debut": debut.strftime("%Y-%m-%dT%H:%M"),
            "fin": fin.strftime("%Y-%m-%dT%H:%M"),
            "jour": creneaux.JOURS[c["jour"]].capitalize(),
            "date": f"{debut.day} {NOMS_MOIS[debut.month - 1].lower()} {debut.year}",
            "horaire": (f"{debut:%H:%M} – {fin:%H:%M}" if fin.date() == debut.date()
                        else f"{debut:%H:%M} – {fin:%d/%m %H:%M}"),
            "duree": creneaux.libelle_duree(duree),
            "presence": None if c["presence"] is None else round(c["presence"] * 100),
            "score": None if c["presence"] is None else round(c["score"] * 100),
            "limite": c["base"] != "categorie",
            "raisons": c["raisons"],
        })
    if not lignes:
        message = (f"Aucun créneau libre sur cette période pour « {projet.lieu} »." if resultat["occupes"]
                   else "Aucun créneau possible sur cette période.")
    elif len(lignes) < creneaux.NB_CRENEAUX:
        message = f"Seulement {len(lignes)} créneau{'x' if len(lignes) > 1 else ''} possible{'s' if len(lignes) > 1 else ''} sur cette période."
    else:
        message = ""
    return JsonResponse({"ok": True, "creneaux": lignes, "message": message})


@admin_required
@require_POST
def visio_creer(request):
    code = request.POST.get("plateforme", "")
    titre = request.POST.get("titre", "")
    debut = _date_locale(request.POST.get("debut"))
    fin = _date_locale(request.POST.get("fin"))
    if code not in visio.PLATEFORMES:
        return JsonResponse({"ok": False, "erreur": "Choisissez Google Meet, Microsoft Teams ou Zoom."}, status=400)
    manuel = visio.lien_creation_manuelle(code, titre, debut, fin)
    if not visio.est_configuree(code):
        return JsonResponse({"ok": False, "erreur": "", "ouvrir": manuel}, status=200)
    try:
        lien = visio.creer_reunion(code, titre, debut, fin)
    except visio.ErreurVisio as exc:
        return JsonResponse({"ok": False, "erreur": str(exc), "ouvrir": manuel}, status=502)
    return JsonResponse({"ok": True, "lien": lien, "plateforme": code})


@admin_required
@require_POST
def publier(request, pk):
    """Brouillon -> Publié (EV-01)."""
    evenement = get_object_or_404(Evenement, pk=pk)
    if not evenement.est_brouillon:
        messages.error(request, "Seul un brouillon peut être publié.")
        return redirect(_url_retour(request, reverse("evenements:detail", args=[pk])))

    # Tous les champs doivent être remplis : sinon on ouvre le formulaire pour les compléter
    manquants = evenement.champs_manquants_publication()
    if evenement.capacite is None:
        manquants.append("Capacité (ou « Capacité illimitée »)")
    if manquants:
        messages.error(
            request,
            "Impossible de publier : complétez d'abord " + ", ".join(manquants)
            + ", puis cliquez sur « Enregistrer et publier ».",
        )
        return redirect("evenements:modifier", pk=pk)
    conflit = evenement.erreur_conflit_de_lieu()
    if conflit:
        messages.error(request, f"Impossible de publier : {conflit}")
        return redirect("evenements:modifier", pk=pk)

    services.publier(evenement)
    messages.success(request, f"« {evenement.titre} » est publié : les utilisateurs peuvent s'inscrire.")
    return redirect(_url_retour(request, reverse("evenements:detail", args=[pk])))


@admin_required
@require_POST
def annuler(request, pk):
    """Publié -> Annulé, avec motif ; les inscrits sont prévenus (EV-01, EV-04)."""
    evenement = get_object_or_404(Evenement, pk=pk)
    form = AnnulationForm(request.POST)
    if evenement.est_annule:
        messages.error(request, "Cet événement est déjà annulé.")
    elif not form.is_valid():
        messages.error(request, "Motif invalide (255 caractères maximum).")
    else:
        nb = services.annuler(evenement, form.cleaned_data["motif"])
        texte = f"L'événement « {evenement.titre} » est annulé."
        if nb:
            texte += f" {nb} inscrit{'s' if nb > 1 else ''} {'ont' if nb > 1 else 'a'} été prévenu{'s' if nb > 1 else ''}."
        messages.success(request, texte)
    return redirect(_url_retour(request, reverse("evenements:detail", args=[pk])))


@admin_required
@require_POST
def retablir(request, pk):
    """Annulé -> Publié ; les inscrits sont prévenus (EV-01, EV-04)."""
    evenement = get_object_or_404(Evenement, pk=pk)
    manquants = evenement.champs_manquants_publication()
    if not evenement.est_annule:
        messages.error(request, "Seul un événement annulé peut être rétabli.")
    elif manquants:
        messages.error(request, "Impossible de rétablir : complétez d'abord " + ", ".join(manquants) + ".")
        return redirect("evenements:modifier", pk=pk)
    elif conflit := evenement.erreur_conflit_de_lieu():
        messages.error(request, f"Impossible de rétablir : {conflit}")
    else:
        services.publier(evenement)
        inscriptions.remplir_places(evenement.pk)
        messages.success(request, f"L'événement « {evenement.titre} » est rétabli.")
    return redirect(_url_retour(request, reverse("evenements:detail", args=[pk])))


@admin_required
def supprimer(request, pk):
    """Suppression d'un événement : page de confirmation (GET), puis suppression (POST)."""
    evenement = get_object_or_404(_evenements(), pk=pk)
    if request.method == "POST":
        titre = evenement.titre
        nb = services.notifier_suppression(evenement)
        evenement.delete()   # les participations sont supprimées avec (CASCADE)
        texte = f"L'événement « {titre} » a été supprimé."
        if nb:
            texte += f" {nb} inscrit{'s' if nb > 1 else ''} {'ont' if nb > 1 else 'a'} été prévenu{'s' if nb > 1 else ''}."
        messages.success(request, texte)
        return redirect("evenements:gestion")
    return render(request, "evenements/supprimer.html", {"evenement": evenement})


# ----------------------------------------------------------------------
# Participants et exports — EV-05
# ----------------------------------------------------------------------
def _participants_filtres(request, evenement):
    """Participants filtrés par ?q= (nom, prénom, e-mail) et ?presence=presents|absents."""
    recherche = request.GET.get("q", "").strip()
    presence = request.GET.get("presence", "tous")
    if presence not in FILTRES_PRESENCE:
        presence = "tous"
    qs = _participants(evenement)
    if recherche:
        qs = qs.filter(
            Q(utilisateur__first_name__icontains=recherche)
            | Q(utilisateur__last_name__icontains=recherche)
            | Q(utilisateur__email__icontains=recherche)
        )
    if presence == "presents":
        qs = qs.filter(present=True)
    elif presence == "absents":
        qs = qs.filter(present=False)
    return qs, recherche, presence


@admin_required
def participants(request, pk):
    """Page complète des participants d'un événement : recherche, filtre de présence,
    liste d'attente (EV-07) et exports CSV / Excel / PDF (EV-05)."""
    inscriptions.expirer_propositions()
    evenement = get_object_or_404(_evenements().select_related("cree_par"), pk=pk)
    qs, recherche, presence = _participants_filtres(request, evenement)
    qs = qs.select_related("avis")   # EV-11 : colonne « Avis »
    tous = _participants(evenement)
    nb_total = tous.count()
    nb_presents = tous.filter(present=True).count()
    params = request.GET.copy()
    params.pop("format", None)
    attente = list(_liste_attente(evenement))
    for rang, p in enumerate(attente, start=1):
        p.rang = rang
    organisateur = request.user.pk in {u.pk for u in evenement.organisateurs}
    evaluable = evenement.cree_par_id == request.user.pk and evenement.est_termine
    evaluees = set(
        EvaluationParticipant.objects.filter(participation__evenement=evenement).values_list("participation_id", flat=True)
    ) if evaluable else set()
    return render(request, "evenements/participants.html", {
        "organisateur": organisateur,
        "evaluable": evaluable,
        "evaluees": evaluees,
        "evenement": evenement,
        "evt": evenement,
        "participants": qs,
        "attente": attente,
        "recherche": recherche,
        "presence": presence,
        "filtres_presence": [
            {"code": "tous", "libelle": FILTRES_PRESENCE["tous"], "nombre": nb_total},
            {"code": "presents", "libelle": FILTRES_PRESENCE["presents"], "nombre": nb_presents},
            {"code": "absents", "libelle": FILTRES_PRESENCE["absents"], "nombre": nb_total - nb_presents},
        ],
        "taux_presence": round(nb_presents * 100 / nb_total) if nb_total else 0,
        "stats_avis": avis_service.statistiques(evenement),
        "export_query": params.urlencode(),
        "page_courante": request.get_full_path(),
    })


def _nom_fichier(evenement, extension):
    date = (timezone.localtime(evenement.date_evenement).strftime("%Y-%m-%d")
            if evenement.date_evenement else "sans-date")
    return f"participants-{slugify(evenement.titre)[:50] or 'evenement'}-{date}.{extension}"


TYPES_EXPORT = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}


@admin_required
def export_participants(request, pk, format):
    """Export des participants CONFIRMÉS (filtres de la page conservés) en CSV, Excel ou PDF.
    Excel et PDF ajoutent la liste d'attente."""
    if format not in TYPES_EXPORT:
        raise Http404("Format inconnu.")
    evenement = get_object_or_404(_evenements().select_related("cree_par"), pk=pk)
    qs, _, _ = _participants_filtres(request, evenement)
    if format == "csv":
        contenu = services.export_csv(evenement, qs)
    elif format == "xlsx":
        contenu = services.export_xlsx(evenement, qs, _liste_attente(evenement))
    else:
        contenu = services.export_pdf(evenement, qs, _liste_attente(evenement))
    reponse = HttpResponse(contenu, content_type=TYPES_EXPORT[format])
    reponse["Content-Disposition"] = f'attachment; filename="{_nom_fichier(evenement, format)}"'
    return reponse


@admin_required
def imprimer_participants(request, pk):
    evenement = get_object_or_404(_evenements().select_related("cree_par"), pk=pk)
    qs, recherche, presence = _participants_filtres(request, evenement)
    participants_liste = list(qs)
    attente = list(_liste_attente(evenement))
    return render(request, "evenements/participants_impression.html", {
        "evenement": evenement,
        "participants": participants_liste,
        "attente": attente,
        "nb_presents": sum(1 for p in participants_liste if p.present),
        "filtre_libelle": FILTRES_PRESENCE[presence],
        "recherche": recherche,
        "maintenant": timezone.now(),
    })


@admin_required
@require_POST
def presence(request, pk):
    """Marque un participant présent ou absent (bascule)."""
    participation = get_object_or_404(
        Participation.objects.select_related("utilisateur", "evenement"), pk=pk, statut=S.CONFIRMEE
    )
    participation.present = not participation.present
    participation.save(update_fields=["present"])
    nom = participation.utilisateur.get_full_name() or participation.utilisateur.email
    etat = "présent" if participation.present else "absent"
    messages.success(request, f"{nom} est marqué {etat}.")
    return redirect(_url_retour(
        request, reverse("evenements:detail", args=[participation.evenement_id])
    ))


@admin_required
@require_POST
def retirer(request, pk):
    """Retire un participant (ex. : inscription en double, demande par e-mail) et le prévient."""
    participation = get_object_or_404(
        Participation.objects.select_related("utilisateur", "evenement").exclude(statut=S.ANNULEE), pk=pk
    )
    evenement, utilisateur = participation.evenement, participation.utilisateur
    inscriptions.desinscrire(evenement.pk, utilisateur, par_admin=True)
    nom = utilisateur.get_full_name() or utilisateur.email
    messages.success(request, f"{nom} a été retiré de « {evenement.titre} ».")
    return redirect(_url_retour(request, reverse("evenements:participants", args=[evenement.pk])))
