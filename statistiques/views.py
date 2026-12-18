import csv
from functools import wraps

from django.apps import apps
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import RapportFiltreForm, RapportGenererForm, RapportModifierForm, RapportStatutForm
from .models import Rapport
from .services import (
    GRANULARITES, JOUR_MAX, MOIS_COMPLETS_MIN, PERIODES, SEMAINE_MIN, STATUTS_A_TRAITER, constats,
    granularite_depuis_requete, granularites_possibles, periode_depuis_requete, tableau_de_bord,
)


def admin_required(view_func):
    """Vérifie que l'utilisateur est authentifié et administrateur DocHub."""
    @wraps(view_func)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not getattr(request.user, "is_admin", False):
            messages.error(request, "Accès réservé aux administrateurs.")
            return redirect("users:dashboard")
        return view_func(request, *args, **kwargs)
    return wrapper


def _get_model_safely(app_label, model_name):
    """Charge un modèle de manière différée (lazy) sans crash si l'app n'existe pas encore."""
    try:
        return apps.get_model(app_label, model_name)
    except LookupError:
        return None


@admin_required
def compteurs(request):
    """US-15 : compteurs globaux (totaux à ce jour) + US-30 : tableau de bord de la période choisie."""
    User = get_user_model()
    Document = _get_model_safely("DocumentApp", "Document") or _get_model_safely("documents", "Document")
    Actualite = _get_model_safely("actualites", "Actualite")
    Evenement = _get_model_safely("evenements", "Evenement")
    Ticket = _get_model_safely("support", "Ticket") or _get_model_safely("tickets", "Ticket")

    def compter(modele, **filtres):
        try:
            return modele.objects.filter(**filtres).count() if modele else 0
        except Exception:
            return 0

    stats = {
        "utilisateurs": User.objects.count(),
        "admins": User.objects.filter(role="ADMIN").count(),
        "documents": compter(Document),
        "actualites": compter(Actualite, statut="PUBLIE"),
        "actualites_brouillons": compter(Actualite, statut="BROUILLON"),
        "evenements": compter(Evenement, statut="PUBLIE"),
        "evenements_annules": compter(Evenement, statut="ANNULE"),
        "tickets_a_traiter": compter(Ticket, statut__in=STATUTS_A_TRAITER),
    }

    # Derniers rapports générés pour aperçu rapide
    derniers_rapports = Rapport.objects.filter(archive=False)[:5]

    # US-30 : vue analytique de la période choisie
    debut, fin, periode = periode_depuis_requete(request.GET)
    granularite = granularite_depuis_requete(request.GET, debut, fin, periode)
    d = tableau_de_bord(debut, fin, granularite)
    possibles = granularites_possibles(debut, fin)

    # Paramètres de la page sans la granularité, pour les liens du sélecteur Jour / Semaine / Mois
    params = request.GET.copy()
    params.pop("g", None)

    # US-53 : contenus les plus utilisés (seules les actions réellement possibles pour un utilisateur)
    tops = [
        {"titre": "Documents les plus téléchargés", "aide": "Nombre de téléchargements sur la période",
         "lignes": d["top_documents"], "url": "DocumentApp:gestion_detail", "couleur": "#0D9488", "unite": ("téléchargement", "téléchargements")},
        {"titre": "Actualités les plus lues", "aide": "Nombre de lectures sur la période (une par lecteur et par 30 min)",
         "lignes": d["top_actualites"], "url": "actualites:detail", "couleur": "#D97706", "unite": ("lecture", "lectures")},
    ]

    raisons = {
        "jour": f"Vue par jour disponible jusqu'à {JOUR_MAX} jours.",
        "semaine": f"Vue par semaine disponible à partir de {SEMAINE_MIN} jours.",
        "mois": f"Vue par mois disponible à partir de {MOIS_COMPLETS_MIN} mois complets.",
    }

    return render(request, "statistiques/compteurs.html", {
        "stats": stats,
        "derniers_rapports": derniers_rapports,
        "tops": tops,
        "duree": d["duree"],
        "d": d,
        "k": d["kpis"],
        "constats": constats(d),
        "debut": debut,
        "fin": fin,
        "aujourd_hui": timezone.localdate(),
        "genere_le": timezone.localtime(),
        "periode": periode,
        "periodes": PERIODES,
        "granularite": granularite,
        "granularites": [(cle, libelle, possibles[cle], raisons[cle]) for cle, libelle in GRANULARITES.items()],
        "params_sans_g": params.urlencode(),
        "chart_data": {
            "labels": d["labels"],
            "titres": d["titres"],
            "notes": d["notes"],
            "notes_activite": d["notes_activite"],
            "partiels": d["partiels"],
            "partiels_activite": d["partiels_activite"],
            "granularite": granularite,
            "series": d["series"],
            "moyenne_mobile": d["moyenne_mobile"],
            "publications": d["publications"],
        },
    })


def _vide(valeur):
    """None -> cellule vide (pas « None » dans Excel)."""
    return "" if valeur is None else valeur


def _cellule(valeur):
    """Neutralise les formules dans un CSV ouvert avec Excel (injection CSV)."""
    if isinstance(valeur, str) and valeur[:1] in ("=", "+", "-", "@"):
        return "'" + valeur
    return valeur


@admin_required
def export_csv(request):
    """US-54 : export CSV des statistiques de la période (séparateur ';' pour Excel FR)."""
    debut, fin, periode = periode_depuis_requete(request.GET)
    d = tableau_de_bord(debut, fin, granularite_depuis_requete(request.GET, debut, fin, periode))
    k = d["kpis"]

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="statistiques_{debut:%Y-%m-%d}_{fin:%Y-%m-%d}.csv"'
    response.write("\ufeff")  # BOM : accents corrects dans Excel
    w = csv.writer(response, delimiter=";")

    w.writerow(["Statistiques Insight Hub", f"du {debut:%d/%m/%Y} au {fin:%d/%m/%Y}"])
    w.writerow([])
    w.writerow(["Comparée à", f"du {d['debut_precedent']:%d/%m/%Y} au {d['fin_precedent']:%d/%m/%Y}"])
    w.writerow([])
    # Mêmes indicateurs et mêmes règles qu'à l'écran : pas de comparaison pour les tickets traités
    # (biais d'ancienneté) ni pour l'activité si le journal ne couvre pas la période précédente.
    w.writerow(["Indicateur", "Période", "Période précédente", "Évolution (%)"])
    for libelle, cle in (("Utilisateurs actifs (distincts)", "actifs"), ("Connexions", "connexions"),
                         ("Lectures d'actualités", "lectures"), ("Téléchargements de documents", "telechargements"),
                         ("Tickets créés", "tickets_crees")):
        w.writerow([libelle, k[cle]["valeur"], _vide(k[cle]["precedent"]), _vide(k[cle]["variation"])])
    w.writerow(["Tickets traités (résolus ou fermés, parmi les créés)", k["tickets_traites"]["valeur"], "", ""])
    w.writerow(["Taux de traitement (%)", _vide(k["taux_traitement"]["valeur"]), "", ""])
    c = d["comptes"]
    w.writerow(["Part des comptes ouverts actifs (%)", _vide(c["pct"]), "", ""])
    w.writerow(["Dont administrateurs actifs", c["admins"], "", ""])
    if d["debut_journal"]:
        w.writerow(["Journal d'activité mesuré depuis le", f"{d['debut_journal']:%d/%m/%Y}", "", ""])

    w.writerow([])
    series = [s for groupe in d["series"].values() for s in groupe]
    w.writerow([GRANULARITES[d["granularite"]]] + [nom for nom, _ in series] + ["Remarque"])
    for i, titre in enumerate(d["titres"]):
        remarque = d["notes"][i] or d["notes_activite"][i] or ""
        w.writerow([titre] + [_vide(valeurs[i]) for _, valeurs in series] + [remarque])
    w.writerow(["Total"] + [sum(v or 0 for v in valeurs) for _, valeurs in series] + [""])

    for titre, cle, colonne in (("Documents les plus téléchargés", "top_documents", "Téléchargements"),
                                ("Actualités les plus lues", "top_actualites", "Lectures")):
        w.writerow([])
        w.writerow([titre, colonne])
        for o in d[cle]:
            w.writerow([_cellule(o["titre"]), o["n"]])

    rep = d["repartitions"]
    w.writerow([])
    w.writerow(["Tickets créés sur la période, par statut actuel", "Nombre"])
    for r in rep["tickets"]:
        w.writerow([r["libelle"], r["n"]])
    w.writerow([])
    w.writerow(["Documents par thématique (tous)", "Nombre"])
    for r in rep["documents"]:
        w.writerow([r["libelle"], r["n"]])
    w.writerow([])
    w.writerow(["Événements de la période", "Date", "Places confirmées", "Capacité", "Liste d'attente", "Remplissage (%)"])
    for e in d["participations"]["lignes"]:
        w.writerow([_cellule(e["titre"]), f"{e['date']:%d/%m/%Y}", e["confirmees"],
                    "sans limite" if e["capacite"] is None else e["capacite"], e["attente"], _vide(e["taux"])])
    p = d["participations"]
    w.writerow(["Taux de remplissage (événements à places limitées)", "", p["confirmees_limites"], p["capacite"], "",
                _vide(p["taux"])])
    w.writerow(["Événements sans limite de places (hors taux)", p["nb_illimites"], p["confirmees_illimites"], "", "", ""])
    return response


@admin_required
def rapport_list(request):
    """US-33 : Liste des rapports générés avec filtres par recherche, statut et archivage."""
    q = request.GET.get("q", "").strip()
    statut = request.GET.get("statut", "").strip()
    archive = request.GET.get("archive", "0").strip()

    qs = Rapport.objects.all()

    # Recherche multi-mots insensible à la casse (titre, description, note)
    if q:
        for word in q.split():
            qs = qs.filter(
                Q(titre__icontains=word)
                | Q(description__icontains=word)
                | Q(note__icontains=word)
            )

    # Filtrage par statut de traitement
    if statut in Rapport.Statut.values:
        qs = qs.filter(statut=statut)

    # Filtrage par archivage (0 = actifs par défaut, 1 = archivés, all = tous)
    if archive == "1":
        qs = qs.filter(archive=True)
    elif archive == "all":
        pass  # Affiche actifs et archivés
    else:
        archive = "0"
        qs = qs.filter(archive=False)

    filtered = bool(q or statut or archive in ("1", "all"))

    paginator = Paginator(qs, 10)  # 10 rapports par page
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(request, "statistiques/rapport_list.html", {
        "page_obj": page_obj,
        "total_rapports": qs.count(),
        "total_global": Rapport.objects.count(),
        "params": {
            "q": q,
            "statut": statut,
            "archive": archive,
        },
        "statuts": Rapport.Statut.choices,
        "filtered": filtered,
    })


@admin_required
def rapport_generer(request):
    """US-32 : Générer un nouveau rapport sur une période choisie."""
    if request.method == "POST":
        form = RapportGenererForm(request.POST)
        if form.is_valid():
            rapport = form.save(commit=False)
            if not rapport.statut:
                rapport.statut = Rapport.Statut.NOUVEAU
            rapport.contenu = rapport.generer_contenu()
            rapport.save()
            messages.success(request, f"Le rapport « {rapport.titre} » a été généré avec succès.")
            return redirect("statistiques:rapport_detail", pk=rapport.pk)
    else:
        form = RapportGenererForm()

    return render(request, "statistiques/rapport_generer.html", {
        "form": form,
    })


@admin_required
def rapport_detail(request, pk):
    """US-51 : Consultation détaillée du rapport en lecture seule."""
    rapport = get_object_or_404(Rapport, pk=pk)
    return render(request, "statistiques/rapport_detail.html", {
        "rapport": rapport,
    })


@admin_required
def rapport_modifier(request, pk):
    """Modifier l'ensemble des informations d'un rapport existant (titre, dates, format, statut, note)."""
    rapport = get_object_or_404(Rapport, pk=pk)
    ancienne_date_debut = rapport.date_debut
    ancienne_date_fin = rapport.date_fin

    if request.method == "POST":
        form = RapportModifierForm(request.POST, instance=rapport)
        if form.is_valid():
            rapport = form.save(commit=False)
            # Si les dates ont été modifiées, recalculer automatiquement la synthèse
            if rapport.date_debut != ancienne_date_debut or rapport.date_fin != ancienne_date_fin:
                rapport.contenu = rapport.generer_contenu()
            rapport.save()
            messages.success(request, f"Le rapport « {rapport.titre} » a été mis à jour avec succès.")
            return redirect("statistiques:rapport_list")
    else:
        form = RapportModifierForm(instance=rapport)

    return render(request, "statistiques/rapport_modifier.html", {
        "form": form,
        "rapport": rapport,
    })


@admin_required
@require_POST
def rapport_statut(request, pk):
    """US-51 : Traitement rapide du changement de statut et note."""
    rapport = get_object_or_404(Rapport, pk=pk)
    form = RapportStatutForm(request.POST, instance=rapport)
    if form.is_valid():
        form.save()
        messages.success(request, f"Statut et note du rapport « {rapport.titre} » mis à jour.")
    else:
        messages.error(request, "Erreur lors de la mise à jour du statut.")
    return redirect("statistiques:rapport_list")


@admin_required
@require_POST
def rapport_archiver(request, pk):
    """US-52 (optionnel) : Archiver ou désarchiver un rapport."""
    rapport = get_object_or_404(Rapport, pk=pk)
    rapport.archive = not rapport.archive
    rapport.save(update_fields=["archive"])
    etat = "archivé" if rapport.archive else "restauré"
    messages.success(request, f"Le rapport « {rapport.titre} » a été {etat}.")
    return redirect("statistiques:rapport_list")


@admin_required
def rapport_supprimer(request, pk):
    """US-52 (optionnel) : Suppression définitive d'un rapport avec page de confirmation."""
    rapport = get_object_or_404(Rapport, pk=pk)
    if request.method == "POST":
        titre = rapport.titre
        rapport.delete()
        messages.success(request, f"Le rapport « {titre} » a été supprimé définitivement.")
        return redirect("statistiques:rapport_list")

    return render(request, "statistiques/rapport_supprimer.html", {
        "rapport": rapport,
    })
