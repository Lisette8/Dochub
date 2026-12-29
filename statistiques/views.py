import csv
from datetime import date, timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import ia
from .exports import cellule, exporter_csv, exporter_pdf, vide
from .forms import RapportGenererForm, RapportModifierForm, RapportStatutForm, ResumeForm
from .models import Rapport
from .services import (
    GRANULARITES, JOUR_MAX, MOIS_COMPLETS_MIN, MOIS_LONG, PERIODES, SEMAINE_MIN, comparaison, compteurs_globaux, constats,
    granularite_depuis_requete, granularites_possibles, periode_depuis_requete, tableau_de_bord,
    tickets_a_traiter,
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


@admin_required
def compteurs(request):
    """US-15 : compteurs globaux (totaux à ce jour) + US-30 : tableau de bord de la période choisie."""
    stats = compteurs_globaux()

    # Derniers rapports générés pour aperçu rapide
    derniers_rapports = Rapport.objects.filter(archive=False)[:5]

    # US-30 : vue analytique de la période choisie
    debut, fin, periode = periode_depuis_requete(request.GET)
    granularite = granularite_depuis_requete(request.GET, debut, fin, periode)
    d = tableau_de_bord(debut, fin, granularite)
    stats["tickets_a_traiter_periode"] = d["kpis"]["tickets_crees"]["valeur"] - d["kpis"]["tickets_traites"]["valeur"]
    possibles = granularites_possibles(debut, fin)

    # Paramètres de la page sans la granularité, pour les liens du sélecteur Jour / Semaine / Mois
    params = request.GET.copy()
    params.pop("g", None)

    # US-53 : contenus les plus utilisés (seules les actions réellement possibles pour un utilisateur)
    tops = [
        {"titre": "Documents les plus téléchargés", "aide": "Nombre de téléchargements sur la période",
         "lignes": d["top_documents"], "url": "DocumentApp:gestion_detail", "couleur": "#1F7A78", "unite": ("téléchargement", "téléchargements")},
        {"titre": "Actualités les plus lues", "aide": "Nombre de lectures sur la période (une par lecteur et par 30 min)",
         "lignes": d["top_actualites"], "url": "actualites:detail", "couleur": "#B9781A", "unite": ("lecture", "lectures")},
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
        w.writerow([libelle, k[cle]["valeur"], vide(k[cle]["precedent"]), vide(k[cle]["variation"])])
    w.writerow(["Tickets traités (résolus ou fermés, parmi les créés)", k["tickets_traites"]["valeur"], "", ""])
    w.writerow(["Taux de traitement (%)", vide(k["taux_traitement"]["valeur"]), "", ""])
    c = d["comptes"]
    w.writerow(["Part des comptes ouverts actifs (%)", vide(c["pct"]), "", ""])
    w.writerow(["Dont administrateurs actifs", c["admins"], "", ""])
    if d["debut_journal"]:
        w.writerow(["Journal d'activité mesuré depuis le", f"{d['debut_journal']:%d/%m/%Y}", "", ""])

    w.writerow([])
    series = [s for groupe in d["series"].values() for s in groupe]
    w.writerow([GRANULARITES[d["granularite"]]] + [nom for nom, _ in series] + ["Remarque"])
    for i, titre in enumerate(d["titres"]):
        remarque = d["notes"][i] or d["notes_activite"][i] or ""
        w.writerow([titre] + [vide(valeurs[i]) for _, valeurs in series] + [remarque])
    w.writerow(["Total"] + [sum(v or 0 for v in valeurs) for _, valeurs in series] + [""])

    for titre, cle, colonne in (("Documents les plus téléchargés", "top_documents", "Téléchargements"),
                                ("Actualités les plus lues", "top_actualites", "Lectures")):
        w.writerow([])
        w.writerow([titre, colonne])
        for o in d[cle]:
            w.writerow([cellule(o["titre"]), o["n"]])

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
        w.writerow([cellule(e["titre"]), f"{e['date']:%d/%m/%Y}", e["confirmees"],
                    "sans limite" if e["capacite"] is None else e["capacite"], e["attente"], vide(e["taux"])])
    p = d["participations"]
    w.writerow(["Taux de remplissage (événements à places limitées)", "", p["confirmees_limites"], p["capacite"], "",
                vide(p["taux"])])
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
            rapport.figer()
            rapport.save()
            messages.success(request, f"Le rapport « {rapport.titre} » a été généré avec succès.")
            return redirect("statistiques:rapport_detail", pk=rapport.pk)
    else:
        form = RapportGenererForm()

    return render(request, "statistiques/rapport_generer.html", {
        "form": form,
    })


@admin_required
@require_POST
def rapport_du_mois(request):
    """US-32 : rapport du mois en un clic, avec une proposition de résumé (US-98). Le résumé reste à valider."""
    fin = timezone.localdate()
    if fin.day == 1:  # le mois commence à peine : rapport du mois qui vient de se terminer
        fin -= timedelta(days=1)
    debut, mois = fin.replace(day=1), MOIS_LONG[fin.month - 1]
    titre = f"Rapport {"d'" if mois[0] in "ao" else "de "}{mois} {fin.year}"

    rapport = Rapport.objects.filter(titre=titre, date_debut=debut, archive=False).first()
    if rapport:  # ni doublon ni écrasement
        suite = "" if rapport.date_fin >= fin else " Pour ajouter les jours suivants, change sa date de fin avec « Modifier »."
        messages.info(request, f"Le « {titre} » existe déjà, jusqu'au {rapport.date_fin:%d/%m/%Y}.{suite}")
        return redirect("statistiques:rapport_detail", pk=rapport.pk)

    rapport = Rapport(titre=titre, date_debut=debut, date_fin=fin,
                      description=f"Activité de la plateforme du {debut:%d/%m/%Y} au {fin:%d/%m/%Y}.")
    rapport.figer()
    rapport.save()  # avant l'appel à l'IA : une panne ne fait pas perdre le rapport
    try:
        rapport.resume_ia = ia.rediger_resume(rapport.donnees)
    except ia.IAIndisponible as exc:
        messages.warning(request, f"Le « {titre} » est créé, mais sans résumé. {exc}")
    else:
        rapport.save(update_fields=["resume_ia"])
        messages.success(request, f"Le « {titre} » est prêt. Relis le résumé proposé, puis valide-le.")
    return redirect("statistiques:rapport_detail", pk=rapport.pk)


@admin_required
def rapport_detail(request, pk):
    """US-51 : Consultation détaillée du rapport en lecture seule."""
    rapport = get_object_or_404(Rapport, pk=pk)
    texte = rapport.resume_ia or rapport.resume
    mots = ia.nombre_de_mots(rapport.resume_ia)
    return render(request, "statistiques/rapport_detail.html", {
        "rapport": rapport,
        "d": rapport.donnees,
        "tickets": tickets_a_traiter(rapport.donnees) if rapport.donnees else None,
        "actions": [{**a, **_liens(a, rapport)} for a in rapport.actions],
        "comparaison": comparaison(rapport.donnees) if rapport.donnees else None,
        "journal": _date(rapport, "debut_journal"),
        "ia_active": ia.active(),
        "mots_en_trop": mots if mots > ia.MOTS_MAX else 0,
        "mots_max": ia.MOTS_MAX,
        "nombres_inconnus": ia.nombres_inconnus(texte, rapport.donnees) if texte and rapport.donnees else [],
    })


def _date(rapport, cle):
    valeur = (rapport.donnees or {}).get(cle)
    return date.fromisoformat(valeur) if valeur else None


def _liens(action, rapport):
    """Adresses de la liste concernée et des éléments cités. Calculées à l'affichage : elles ne vieillissent pas en base."""
    listes = {
        "tickets": ("Voir les tickets", reverse("support:gestion")
                    + f"?sans_reponse=on&depuis={rapport.date_debut:%Y-%m-%d}&jusqua={rapport.date_fin:%Y-%m-%d}", None),
        "evenements": ("Voir les événements", reverse("evenements:gestion") + "?filtre=a_venir", "evenements:detail"),
        "documents": ("Voir les documents", reverse("DocumentApp:gestion"), "DocumentApp:gestion_detail"),
        "actualites": ("Voir les actualités", reverse("actualites:gestion_liste") + "?statut=PUBLIE", "actualites:gestion_modifier"),
    }
    libelle, url, route = listes[action["cle"]]
    return {"lien": libelle, "url": url,
            "elements": [{**e, "url": reverse(route, args=[e["pk"]])} for e in action["elements"]] if route else []}


def _rapport_calcule(request, pk):
    """Rapport dont les chiffres sont figés, ou None avec un message (rapport créé avant le sprint 3)."""
    rapport = get_object_or_404(Rapport, pk=pk)
    if rapport.donnees:
        return rapport
    messages.error(request, "Calcule d'abord les chiffres de ce rapport.")
    return None


@admin_required
@require_POST
def rapport_calculer(request, pk):
    """US-15 : ajoute les chiffres à un rapport créé avant le sprint 3. Un rapport déjà calculé ne change pas."""
    rapport = get_object_or_404(Rapport, pk=pk)
    if not rapport.donnees:
        rapport.figer()
        rapport.save(update_fields=["donnees", "resume_ia", "priorites"])
        messages.success(request, "Les chiffres du rapport ont été calculés et enregistrés.")
    return redirect("statistiques:rapport_detail", pk=pk)


@admin_required
def rapport_csv(request, pk):
    """US-54 : chiffres enregistrés du rapport, en CSV."""
    rapport = _rapport_calcule(request, pk)
    return exporter_csv(rapport) if rapport else redirect("statistiques:rapport_detail", pk=pk)


@admin_required
def rapport_pdf(request, pk):
    """US-54 : rapport complet en PDF, avec le résumé seulement s'il est validé."""
    rapport = _rapport_calcule(request, pk)
    return exporter_pdf(rapport) if rapport else redirect("statistiques:rapport_detail", pk=pk)


@admin_required
@require_POST
def rapport_resume(request, pk):
    """US-98 : générer une proposition, la valider ou la retirer. Seule la validation touche au résumé enregistré."""
    rapport = _rapport_calcule(request, pk)
    action = request.POST.get("action")
    if rapport is None:
        pass
    elif action == "generer":
        try:
            rapport.resume_ia = ia.rediger_resume(rapport.donnees)
        except ia.IAIndisponible as exc:
            messages.error(request, f"{exc} Le rapport reste complet ; réessaie dans quelques instants.")
        else:
            rapport.save(update_fields=["resume_ia"])
            messages.success(request, "Proposition rédigée : relis-la avant de la valider.")
    elif action == "valider" and not rapport.resume_ia:
        messages.error(request, "Un résumé validé n'est plus modifiable. Demande une nouvelle proposition pour le remplacer.")
    elif action == "valider":
        form = ResumeForm(request.POST)
        if form.is_valid():
            rapport.resume, rapport.resume_ia = form.cleaned_data["resume"], ""
            rapport.resume_valide_le = timezone.now()
            rapport.save(update_fields=["resume", "resume_ia", "resume_valide_le"])
            messages.success(request, "Le résumé est validé et apparaît dans le PDF.")
        else:
            messages.error(request, form.errors["resume"][0])
    elif action == "retirer":
        rapport.resume_ia = ""
        rapport.save(update_fields=["resume_ia"])
        messages.success(request, "La proposition de l'IA a été retirée.")
    return redirect(reverse("statistiques:rapport_detail", args=[pk]) + "#resume")


@admin_required
@require_POST
def rapport_priorites(request, pk):
    """US-99 : demander à l'IA un ordre de priorité, ou revenir à l'ordre normal."""
    rapport = _rapport_calcule(request, pk)
    if rapport is None:
        pass
    elif request.POST.get("action") == "retirer":
        rapport.priorites = None
        rapport.save(update_fields=["priorites"])
    elif rapport.donnees["actions"]:
        try:
            rapport.priorites = ia.prioriser(rapport.donnees)
        except ia.IAIndisponible as exc:
            messages.error(request, f"{exc} L'ordre actuel est conservé.")
        else:
            rapport.save(update_fields=["priorites"])
    return redirect(reverse("statistiques:rapport_detail", args=[pk]) + "#actions")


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
            # Si les dates ont été modifiées, recalculer automatiquement les chiffres
            if rapport.date_debut != ancienne_date_debut or rapport.date_fin != ancienne_date_fin:
                rapport.figer()
            rapport.save()
            messages.success(request, f"Le rapport « {rapport.titre} » a été mis à jour avec succès.")
            return redirect("statistiques:rapport_detail", pk=rapport.pk)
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
