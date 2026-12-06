"""Remplit la base avec des données de démonstration réalistes pour tester le tableau de bord.

    python manage.py generer_activite_demo            # crée la démo sur 90 jours
    python manage.py generer_activite_demo --reset    # supprime uniquement la démo
    python manage.py generer_activite_demo --vider-activite   # vide aussi tout le journal d'activité, puis recrée la démo

Les données de démo sont reconnaissables et supprimables sans toucher aux vraies données :
- utilisateurs : adresse e-mail en @demo.dochub.test ;
- documents, actualités, événements, tickets : description terminée par « (donnée de démonstration) » ;
- activités : celles des utilisateurs de démo.
Les autres apps sont seulement lues ou alimentées, jamais modifiées.
"""
import math
import random
from datetime import datetime, timedelta, timezone as dt_timezone

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from statistiques.models import Activite

DOMAINE = "demo.dochub.test"
MARQUEUR = " (donnée de démonstration)"

PRENOMS = ["Yasmine", "Omar", "Sarra", "Mehdi", "Ines", "Karim", "Nour", "Aziz", "Lina", "Hamza", "Rania", "Youssef",
           "Salma", "Ahmed", "Mariem", "Bilel", "Emna", "Walid", "Asma", "Fares", "Chaima", "Anis", "Hiba", "Sami"]
NOMS = ["Ben Ali", "Trabelsi", "Gharbi", "Jaziri", "Mansour", "Bouaziz", "Haddad", "Khelifi", "Saidi", "Mejri",
        "Ayari", "Chaabane", "Dridi", "Hammami", "Ferchichi", "Zouari"]

DOCUMENTS = {
    "TECHNIQUE": ["Guide d'installation Docker", "Architecture de la plateforme", "Procédure de sauvegarde Oracle",
                  "Bonnes pratiques Git", "Configuration du VPN", "Manuel de l'API REST", "Déploiement en production",
                  "Checklist sécurité des mots de passe", "Guide Django pour débutants", "Supervision des serveurs"],
    "ADMINISTRATIF": ["Procédure de remboursement des frais", "Calendrier administratif 2026", "Demande de matériel",
                      "Organigramme du service", "Règlement intérieur", "Modèle de compte rendu de réunion"],
    "RH": ["Procédure de demande de congés", "Livret d'accueil des nouveaux arrivants", "Grille des entretiens annuels",
           "Politique de télétravail", "Mutuelle et avantages sociaux", "Charte du droit à la déconnexion"],
    "FORMATION": ["Formation Python pour la data", "Tutoriel PL/SQL", "Introduction au machine learning",
                  "Guide Power BI", "Parcours d'intégration développeur", "Atelier Scrum et agilité",
                  "Cours de communication écrite", "Prise en main de DocHub"],
    "JURIDIQUE": ["Charte informatique", "Politique RGPD et données personnelles", "Modèle de convention de stage",
                  "Conditions d'utilisation de DocHub"],
    "AUTRE": ["Plan d'accès aux locaux", "Annuaire des services", "FAQ générale"],
}
ACTUALITES = [
    ("ANNONCE", "Lancement officiel de DocHub"), ("ANNONCE", "Nouvelle version de la recherche documentaire"),
    ("ANNONCE", "Maintenance prévue samedi matin"), ("ANNONCE", "Ouverture des inscriptions au hackathon"),
    ("ANNONCE", "Nouveaux guides de formation disponibles"), ("ANNONCE", "Mise à jour de la charte informatique"),
    ("EVENEMENT", "Retour sur la conférence cybersécurité"), ("EVENEMENT", "Photos de la journée d'intégration"),
    ("EVENEMENT", "Atelier Power BI : places limitées"), ("EVENEMENT", "Résultats du hackathon d'automne"),
    ("INFO_GENERALE", "Fermeture exceptionnelle du service RH"), ("INFO_GENERALE", "Rappel : sauvegardez vos fichiers"),
    ("INFO_GENERALE", "Bienvenue aux nouveaux stagiaires"), ("INFO_GENERALE", "Sondage de satisfaction : les résultats"),
    ("INFO_GENERALE", "Conseils pour bien utiliser l'assistant"), ("INFO_GENERALE", "Nouveau partenariat avec l'université"),
    ("ANNONCE", "Le support répond désormais en 24 h"), ("INFO_GENERALE", "Planning des congés de fin d'année"),
    ("EVENEMENT", "Afterwork de décembre"), ("ANNONCE", "Nouvelle rubrique juridique"),
]
EVENEMENTS = [
    ("ATELIER", "Atelier Git avancé"), ("ATELIER", "Atelier Power BI"), ("CONFERENCE", "Conférence cybersécurité"),
    ("CONFERENCE", "Conférence IA générative"), ("FORMATION", "Formation Oracle SQL"), ("FORMATION", "Formation Django"),
    ("REUNION", "Réunion d'équipe mensuelle"), ("REUNION", "Revue de sprint"), ("HACKATHON", "Hackathon d'automne"),
    ("HACKATHON", "Hackathon open data"), ("SOCIAL", "Journée d'intégration"), ("SOCIAL", "Afterwork de décembre"),
    ("FORMATION", "Formation premiers secours"), ("ATELIER", "Atelier rédaction de CV"),
]
LIEUX = ["Salle A12", "Amphithéâtre B", "Salle de réunion 3", "Espace coworking", "Auditorium"]
TICKETS = {
    "TECHNIQUE": ["Impossible de me connecter", "La page documents ne charge pas", "Erreur 500 à l'envoi du formulaire",
                  "Le téléchargement s'arrête à 50 %", "Mot de passe non reçu par e-mail", "Affichage cassé sur mobile"],
    "DOCUMENT": ["Document introuvable dans la recherche", "Version obsolète du guide", "Lien mort dans la procédure",
                 "Question sur la charte informatique"],
    "ACCES": ["Demande d'accès à l'espace RH", "Compte bloqué après plusieurs essais", "Accès administrateur demandé"],
    "SUGGESTION": ["Ajouter un mode sombre", "Pouvoir filtrer par date", "Notifications par e-mail"],
    "AUTRE": ["Question générale", "Problème d'inscription à un événement"],
}


def _date_passee(maintenant, jours):
    """Date dans les `jours` derniers jours, plus fréquente vers aujourd'hui (plateforme en croissance),
    surtout en semaine et aux heures de bureau."""
    while True:
        age = jours * (1 - math.sqrt(random.random()))
        d = maintenant - timedelta(days=age)
        if d.weekday() < 5 or random.random() < 0.25:
            return d.replace(hour=random.randint(8, 18), minute=random.randint(0, 59))


def _modele(app_label, nom):
    try:
        return apps.get_model(app_label, nom)
    except LookupError:
        return None


class Command(BaseCommand):
    help = "Crée (ou supprime avec --reset) des données de démonstration réalistes pour les statistiques."

    def add_arguments(self, parser):
        parser.add_argument("--jours", type=int, default=90, help="Période couverte (défaut : 90 jours).")
        parser.add_argument("--reset", action="store_true", help="Supprime uniquement les données de démonstration.")
        parser.add_argument("--vider-activite", action="store_true",
                            help="Supprime aussi TOUTES les activités enregistrées (y compris les vraies).")

    def handle(self, *args, jours, reset, vider_activite, **options):
        self.User = get_user_model()
        self.Document = _modele("DocumentApp", "Document")
        self.Actualite = _modele("actualites", "Actualite")
        self.Evenement = _modele("evenements", "Evenement")
        self.Ticket = _modele("support", "Ticket")

        if vider_activite:
            n, _ = Activite.objects.all().delete()
            self.stdout.write(f"{n} activités supprimées.")
        self.supprimer()
        if reset:
            return
        with transaction.atomic():
            self.creer(max(7, jours))

    # ------------------------------------------------------------------ suppression
    def supprimer(self):
        # Les documents de démo n'ont jamais été indexés : pas d'appel Qdrant à leur suppression
        # (le signal est seulement débranché pendant cette commande, rien n'est modifié dans DocumentApp).
        from django.db.models.signals import post_delete
        post_delete.disconnect(sender=self.Document, dispatch_uid="documentapp.delete_document")
        demo_users = self.User.objects.filter(email__endswith="@" + DOMAINE)
        n_act, _ = Activite.objects.filter(utilisateur__in=demo_users).delete()
        compte = [f"{n_act} activités"]
        for modele, champ, libelle in (
            (self.Document, "descDocument", "documents"),
            (self.Actualite, "description", "actualités"),
            (self.Evenement, "description", "événements"),
            (self.Ticket, "description", "tickets"),
        ):
            if modele is not None:
                n, _ = modele.objects.filter(**{f"{champ}__endswith": MARQUEUR}).delete()
                compte.append(f"{n} {libelle}")
        n, _ = demo_users.delete()
        compte.append(f"{n} utilisateurs de démo et objets liés")
        self.stdout.write("Démo supprimée : " + ", ".join(compte) + ".")

    # ------------------------------------------------------------------ création
    def creer(self, jours):
        maintenant = timezone.now()

        # Utilisateurs : inscriptions étalées, en hausse
        users = []
        for i in range(45):
            prenom, nom = random.choice(PRENOMS), random.choice(NOMS)
            u = self.User.objects.create_user(
                email=f"{prenom}.{nom}.{i}@{DOMAINE}".lower().replace(" ", ""),
                first_name=prenom, last_name=nom,
            )
            u.date_joined = _date_passee(maintenant, jours)
            u.save(update_fields=["date_joined"])
            users.append(u)
        admins = list(self.User.objects.filter(role="ADMIN").exclude(email__endswith="@" + DOMAINE)) or users[:2]

        documents = self._documents(maintenant, jours, admins)
        actualites = self._actualites(maintenant, jours)
        self._evenements(maintenant, jours, admins, users)
        n_tickets = self._tickets(maintenant, jours, users, admins)
        n_act = self._activite(maintenant, jours, users, documents, actualites)

        self.stdout.write(self.style.SUCCESS(
            f"Démo créée sur {jours} jours : {len(users)} utilisateurs, {len(documents)} documents, "
            f"{len(actualites)} actualités publiées, {n_tickets} tickets, {n_act} activités."
        ))

    def _dater(self, modele, objets_dates, **extra):
        # update() contourne auto_now_add / auto_now pour antidater les objets
        for obj, d in objets_dates:
            modele.objects.filter(pk=obj.pk).update(created_at=d, **{k: v(obj, d) for k, v in extra.items()})

    def _documents(self, maintenant, jours, admins):
        if self.Document is None:
            return []
        # bulk_create n'envoie pas post_save : pas d'indexation Qdrant pour des documents sans fichier
        self.Document.objects.bulk_create([
            self.Document(titreDocument=titre, thematique=theme, type_document=random.choice(["PDF", "PDF", "MD", "TXT"]),
                          descDocument=f"Document de référence : {titre.lower()}.{MARQUEUR}", auteur=random.choice(admins))
            for theme, titres in DOCUMENTS.items() for titre in titres
        ])
        objets = list(self.Document.objects.filter(descDocument__endswith=MARQUEUR))
        dates = [(o, _date_passee(maintenant, jours)) for o in objets]
        self._dater(self.Document, dates, updated_at=lambda o, d: d)
        return [(o.pk, d) for o, d in dates]

    def _actualites(self, maintenant, jours):
        if self.Actualite is None:
            return []
        self.Actualite.objects.bulk_create([
            self.Actualite(titre=titre, categorie=cat, statut="PUBLIE" if i % 6 else "BROUILLON",
                           description=f"{titre}. Retrouvez tous les détails dans cette actualité.{MARQUEUR}")
            for i, (cat, titre) in enumerate(ACTUALITES)
        ])
        objets = list(self.Actualite.objects.filter(description__endswith=MARQUEUR))
        dates = [(o, _date_passee(maintenant, jours)) for o in objets]
        self._dater(self.Actualite, dates, updated_at=lambda o, d: d)
        return [(o.pk, d) for o, d in dates if o.statut == "PUBLIE"]

    def _evenements(self, maintenant, jours, admins, users):
        if self.Evenement is None:
            return
        objets = []
        for cat, titre in EVENEMENTS:
            debut = maintenant + timedelta(days=random.randint(-jours // 2, 45), hours=random.randint(-3, 3))
            debut = debut.replace(hour=random.choice([9, 10, 14, 16]), minute=0, second=0, microsecond=0)
            objets.append(self.Evenement(
                titre=titre, categorie=cat, statut="PUBLIE", mode="PRESENTIEL", lieu=random.choice(LIEUX),
                date_evenement=debut, date_fin=debut + timedelta(hours=2), capacite=random.choice([None, 15, 20, 20, 30, 50]),  # None = places illimitées
                description=f"{titre} ouvert à tous les membres de la plateforme.{MARQUEUR}", cree_par=random.choice(admins),
            ))
        self.Evenement.objects.bulk_create(objets)
        crees = list(self.Evenement.objects.filter(description__endswith=MARQUEUR))
        # Un événement est créé 1 à 4 semaines avant sa date (et jamais dans le futur)
        dates = [(o, min(maintenant, o.date_evenement - timedelta(days=random.randint(7, 28)))) for o in crees]
        self._dater(self.Evenement, dates, updated_at=lambda o, d: d)
        self._participations(dates, users, maintenant)

    def _participations(self, evenements_dates, users, maintenant):
        """Inscriptions des utilisateurs de démo, selon les règles du module Événements :
        une inscription par personne et par événement, places confirmées dans la limite de la capacité,
        liste d'attente seulement quand l'événement est complet, quelques désinscriptions (ANNULEE).
        Chaque inscription est datée entre la création de l'événement (et du compte) et la date de l'événement.
        Supprimées avec les utilisateurs et événements de démo par --reset (cascade)."""
        Participation = _modele("evenements", "Participation")
        if Participation is None:
            return
        inscrits_le = dict(self.User.objects.filter(pk__in=[u.pk for u in users]).values_list("pk", "date_joined"))
        lignes, dates = [], []
        for e, cree in evenements_dates:
            fin = min(maintenant, e.date_evenement)
            # seuls les comptes qui existaient avant l'événement peuvent s'inscrire
            possibles = [u for u in users if inscrits_le[u.pk] < fin]
            if not possibles or cree >= fin:
                continue
            # demande variable : de 30 % à 130 % de la capacité (ou 5 à 25 personnes si illimité)
            voulu = random.randint(max(1, e.capacite * 3 // 10), e.capacite * 13 // 10) if e.capacite else random.randint(5, 25)
            interesses = random.sample(possibles, k=min(len(possibles), voulu))
            arrivees = sorted(((random.uniform(max(cree, inscrits_le[u.pk]).timestamp(), fin.timestamp()), u)
                               for u in interesses), key=lambda a: a[0])
            confirmees = 0
            for horodatage, u in arrivees:  # ordre d'arrivée = ordre de la liste d'attente
                if e.capacite is None or confirmees < e.capacite:
                    statut = "ANNULEE" if random.random() < 0.08 else "CONFIRMEE"  # une place annulée est libérée
                    confirmees += statut == "CONFIRMEE"
                else:
                    statut = "LISTE_ATTENTE"
                lignes.append(Participation(evenement=e, utilisateur=u, statut=statut))
                dates.append(datetime.fromtimestamp(horodatage, tz=dt_timezone.utc))
        Participation.objects.bulk_create(lignes)  # bulk_create : aucun e-mail ni rappel déclenché
        # update() contourne auto_now_add pour dater chaque inscription
        crees = Participation.objects.filter(evenement__in=[e for e, _ in evenements_dates]).values_list("pk", "evenement_id", "utilisateur_id")
        quand = {(l.evenement_id, l.utilisateur_id): d for l, d in zip(lignes, dates)}
        for pk, ev, ut in crees:
            Participation.objects.filter(pk=pk).update(date_inscription=quand[(ev, ut)])

    def _tickets(self, maintenant, jours, users, admins):
        if self.Ticket is None:
            return 0
        lignes = []
        for _ in range(110):
            cat = random.choices(list(TICKETS), weights=[5, 3, 2, 1, 1])[0]
            lignes.append(self.Ticket(
                titre=random.choice(TICKETS[cat]), categorie=cat, auteur=random.choice(users),
                priorite=random.choices(["BASSE", "NORMALE", "HAUTE", "URGENTE"], weights=[2, 5, 2, 1])[0],
                description=f"Bonjour, je rencontre ce problème depuis ce matin. Merci de votre aide.{MARQUEUR}",
            ))
        self.Ticket.objects.bulk_create(lignes)
        tickets = list(self.Ticket.objects.filter(description__endswith=MARQUEUR))
        for t in tickets:
            cree = _date_passee(maintenant, jours)
            age = (maintenant - cree).days
            # Plus un ticket est ancien, plus il a de chances d'être traité
            if age > 10:
                statut = random.choices(["RESOLU", "FERME", "EN_COURS", "EN_ATTENTE"], weights=[5, 4, 1, 1])[0]
            elif age > 3:
                statut = random.choices(["RESOLU", "EN_COURS", "EN_ATTENTE", "OUVERT"], weights=[3, 3, 2, 2])[0]
            else:
                statut = random.choices(["OUVERT", "EN_COURS", "RESOLU"], weights=[5, 3, 1])[0]
            modifie = cree
            if statut in ("RESOLU", "FERME"):
                modifie = min(maintenant, cree + timedelta(hours=random.choice([3, 8, 20, 30, 48, 72, 120])))
            elif statut != "OUVERT":
                modifie = min(maintenant, cree + timedelta(hours=random.randint(1, 24)))
            self.Ticket.objects.filter(pk=t.pk).update(
                statut=statut, created_at=cree, updated_at=modifie,
                assigne_a=random.choice(admins) if statut != "OUVERT" else None,
            )
        return len(tickets)

    def _activite(self, maintenant, jours, users, documents, actualites):
        # Contenus existants (démo + vrais) : quelques-uns très populaires, beaucoup peu consultés
        docs = documents + [(pk, maintenant - timedelta(days=jours)) for pk in self.Document.objects.exclude(
            descDocument__endswith=MARQUEUR).values_list("pk", flat=True)] if self.Document else []
        actus = actualites + [(pk, maintenant - timedelta(days=jours)) for pk in self.Actualite.objects.filter(
            statut="PUBLIE").exclude(description__endswith=MARQUEUR).values_list("pk", flat=True)] if self.Actualite else []
        # Popularité « longue traîne » : rang tiré au hasard, poids 1/rang
        poids_docs = {pk: 1 / (r + 1) for r, (pk, _) in enumerate(random.sample(docs, len(docs)))}
        poids_actus = {pk: 1 / (r + 1) for r, (pk, _) in enumerate(random.sample(actus, len(actus)))}

        lignes = []
        for j in range(jours, -1, -1):
            jour = maintenant - timedelta(days=j)
            # week-end plus calme, mais jamais vide
            presence = 0.12 if jour.weekday() >= 5 else 0.5
            inscrits = [u for u in users if u.date_joined <= jour]
            docs_dispo = [pk for pk, d in docs if d <= jour]
            actus_dispo = [pk for pk, d in actus if d <= jour]

            def instant():
                return min(maintenant, jour.replace(hour=random.randint(8, 19), minute=random.randint(0, 59)))

            for u in inscrits:
                if random.random() > presence:
                    continue
                lignes.append(Activite(type=Activite.Type.CONNEXION, utilisateur=u, created_at=instant()))
                # Un utilisateur ne peut que télécharger un document (la fiche est réservée aux admins)
                for _ in range(random.choice([0, 0, 1, 1, 2])):
                    if docs_dispo:
                        pk = random.choices(docs_dispo, [poids_docs[p] for p in docs_dispo])[0]
                        lignes.append(Activite(type=Activite.Type.TELECHARGEMENT, utilisateur=u, objet_id=pk, created_at=instant()))
                # Au plus une lecture par actualité et par jour (règle de dédoublonnage du journal)
                if actus_dispo and random.random() < 0.6:
                    for pk in set(random.choices(actus_dispo, [poids_actus[p] for p in actus_dispo], k=random.randint(1, 2))):
                        lignes.append(Activite(type=Activite.Type.CONSULTATION_ACTUALITE, utilisateur=u, objet_id=pk, created_at=instant()))
        Activite.objects.bulk_create(lignes, batch_size=500)
        return len(lignes)
