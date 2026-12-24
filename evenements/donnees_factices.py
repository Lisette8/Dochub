import random
from datetime import datetime, time, timedelta

from django.contrib.auth.hashers import make_password
from django.utils import timezone

from users.models import User

from .models import Consultation, Evenement, Favori, Participation

DOMAINE = "reco.insighthub.test"
C = Evenement.Categorie
S = Participation.Statut

THEMES = {
    "Développement web": [
        ("Atelier Django", C.ATELIER, "Créer une application web avec Python et Django : modèles, vues et templates."),
        ("Initiation à React", C.FORMATION, "Composants, états et navigation pour construire une interface web moderne."),
        ("Conférence API REST", C.CONFERENCE, "Concevoir, documenter et sécuriser des API web avec Python."),
        ("Atelier CSS moderne", C.ATELIER, "Grilles, mise en page responsive et animations pour les sites web."),
        ("Hackathon applications web", C.HACKATHON, "Développer une application web complète en équipe avec Django et JavaScript."),
        ("Atelier Django avancé", C.ATELIER, "Optimiser les requêtes, les tests et le déploiement d'une application web Django."),
        ("Formation JavaScript", C.FORMATION, "Programmer le navigateur : événements, fetch et modules pour le web."),
        ("Rencontre des développeurs web", C.CONFERENCE, "Retours d'expérience sur Python, Django et les interfaces web."),
    ],
    "Cybersécurité": [
        ("Atelier tests d'intrusion", C.ATELIER, "Analyser les vulnérabilités d'un réseau et rédiger un rapport de sécurité."),
        ("Conférence cybersécurité", C.CONFERENCE, "Hameçonnage, mots de passe et protection contre le piratage informatique."),
        ("Formation sécurité des réseaux", C.FORMATION, "Pare-feu, chiffrement et surveillance d'un réseau informatique."),
        ("Capture the flag", C.HACKATHON, "Défis de sécurité informatique et de cryptographie en équipe."),
        ("Atelier cryptographie", C.ATELIER, "Chiffrement, signatures et certificats pour protéger les données."),
        ("Atelier analyse de vulnérabilités", C.ATELIER, "Rechercher et corriger les failles de sécurité d'un serveur."),
        ("Formation réponse aux cyberattaques", C.FORMATION, "Détecter une attaque informatique, isoler les machines et restaurer."),
        ("Conférence protection des données", C.CONFERENCE, "Sécurité informatique, chiffrement et prévention du piratage."),
    ],
    "Intelligence artificielle": [
        ("Atelier machine learning", C.ATELIER, "Entraîner un modèle de classification avec Scikit-learn."),
        ("Conférence IA générative", C.CONFERENCE, "Modèles de langage, usages et limites de l'intelligence artificielle."),
        ("Formation réseaux de neurones", C.FORMATION, "Apprentissage profond : couches, entraînement et évaluation d'un modèle."),
        ("Hackathon data et IA", C.HACKATHON, "Construire un modèle prédictif à partir de données ouvertes."),
        ("Atelier traitement du langage", C.ATELIER, "Représenter des textes avec des embeddings et un modèle de langage."),
        ("Atelier vision par ordinateur", C.ATELIER, "Reconnaître des images avec un modèle d'intelligence artificielle."),
        ("Formation science des données", C.FORMATION, "Préparer des données et entraîner un modèle d'apprentissage automatique."),
        ("Conférence éthique de l'IA", C.CONFERENCE, "Biais, transparence et responsabilité des modèles d'intelligence artificielle."),
    ],
    "Sport et bien-être": [
        ("Tournoi de football", C.SOCIAL, "Matchs de football à cinq, équipes mixtes sur le terrain du campus."),
        ("Séance de yoga", C.SOCIAL, "Étirements, respiration et relaxation pour réduire le stress."),
        ("Course à pied du campus", C.SOCIAL, "Parcours sportif de cinq kilomètres, échauffement et ravitaillement."),
        ("Atelier nutrition du sportif", C.ATELIER, "Bien manger avant et après l'effort physique et le sport."),
        ("Tournoi de basket", C.SOCIAL, "Matchs de basket par équipes, sport et bonne humeur."),
        ("Tournoi de volley", C.SOCIAL, "Matchs sportifs de volley par équipes mixtes."),
        ("Initiation à la méditation", C.ATELIER, "Respiration, relaxation et bien-être contre le stress."),
        ("Journée sportive", C.SOCIAL, "Football, basket et course à pied par équipes."),
    ],
    "Culture": [
        ("Visite du musée du Bardo", C.SOCIAL, "Découverte des mosaïques romaines et de l'histoire avec un guide."),
        ("Ciné-débat", C.SOCIAL, "Projection d'un film puis discussion sur le cinéma et la société."),
        ("Atelier photographie", C.ATELIER, "Composition, lumière et exposition artistique des photos."),
        ("Concert de musique tunisienne", C.SOCIAL, "Musique, chant et patrimoine avec des artistes locaux."),
        ("Conférence patrimoine", C.CONFERENCE, "Histoire, monuments et art de la médina de Tunis."),
        ("Visite de Carthage", C.SOCIAL, "Découverte du patrimoine et de l'histoire antique avec un guide."),
        ("Atelier peinture", C.ATELIER, "Couleurs, composition et art pour exposer une première toile."),
        ("Rencontre littéraire", C.CONFERENCE, "Lecture, histoire et discussion avec une autrice tunisienne."),
    ],
    "Carrière": [
        ("Atelier rédaction de CV", C.ATELIER, "Mettre en valeur son parcours pour candidater à un emploi."),
        ("Forum de recrutement", C.CONFERENCE, "Rencontrer des entreprises, des recruteurs et trouver un stage."),
        ("Simulation d'entretien", C.ATELIER, "Préparer un entretien d'embauche avec des recruteurs."),
        ("Formation prise de parole", C.FORMATION, "Structurer un exposé oral et gérer son stress professionnel."),
        ("Conférence entrepreneuriat", C.CONFERENCE, "Créer son entreprise, trouver des clients et un financement."),
        ("Atelier profil LinkedIn", C.ATELIER, "Valoriser son parcours professionnel et contacter des recruteurs."),
        ("Formation négociation salariale", C.FORMATION, "Préparer son entretien et son projet professionnel."),
        ("Rencontre anciens et recruteurs", C.CONFERENCE, "Emploi, stage et parcours professionnel des diplômés."),
    ],
}
NB_PASSES = 5
MOMENTS = {
    C.ATELIER: [(5, 10, 0.92), (1, 10, 0.6)],
    C.CONFERENCE: [(3, 17, 0.88), (0, 9, 0.55)],
    C.FORMATION: [(2, 14, 0.85), (4, 9, 0.6)],
    C.HACKATHON: [(5, 9, 0.8)],
    C.SOCIAL: [(4, 18, 0.9), (2, 12, 0.6)],
}
PRENOMS = ["Yasmine", "Omar", "Sarra", "Mehdi", "Ines", "Karim", "Nour", "Aziz", "Lina", "Hamza"]
NOMS = ["Trabelsi", "Gharbi", "Jaziri", "Mansour", "Bouaziz", "Haddad", "Saidi", "Mejri"]


def supprimer():
    comptes = User.objects.filter(email__endswith=f"@{DOMAINE}")
    evenements = Evenement.objects.filter(cree_par__in=comptes)
    nombres = evenements.count(), comptes.count()
    evenements.delete()
    comptes.delete()
    return nombres


def _date(aujourd_hui, jours, jour, heure):
    date = aujourd_hui + timedelta(days=jours)
    date += timedelta(days=(jour - date.weekday()) % 7)
    return timezone.make_aware(datetime.combine(date, time(heure)))


def generer(graine=42, nb_utilisateurs=60, mot_de_passe=None):
    alea = random.Random(graine)
    maintenant = timezone.now()
    aujourd_hui = timezone.localdate()
    secret = make_password(mot_de_passe)
    admin = User.objects.create(
        email=f"organisation@{DOMAINE}", first_name="Organisation", last_name="Démo", role=User.Role.ADMIN,
        password=secret,
    )
    User.objects.bulk_create([
        User(email=f"membre{i:03d}@{DOMAINE}", first_name=alea.choice(PRENOMS), last_name=alea.choice(NOMS), password=secret)
        for i in range(1, nb_utilisateurs + 1)
    ])
    utilisateurs = list(
        User.objects.filter(email__startswith="membre", email__endswith=f"@{DOMAINE}").order_by("email")
    )

    presence, themes, passes, futurs, interdits = {}, {}, [], [], {}

    def creer(theme, titre, categorie, description, debut, **valeurs):
        champs = {"capacite": 200, "statut": Evenement.Statut.PUBLIE, **valeurs}
        evenement = Evenement.objects.create(
            titre=titre, categorie=categorie, description=description, domaine=theme, cree_par=admin,
            lieu=f"Salle {theme} {len(themes) + 1}", date_evenement=debut, date_fin=debut + timedelta(hours=2), **champs,
        )
        themes[evenement.pk] = theme
        return evenement

    for theme, modeles in THEMES.items():
        for i, (titre, categorie, description) in enumerate(modeles):
            jour, heure, taux = MOMENTS[categorie][i % len(MOMENTS[categorie])]
            if i < NB_PASSES:
                evenement = creer(theme, titre, categorie, description, _date(aujourd_hui, -21 * (i + 1) - 7, jour, heure))
                presence[evenement.pk] = taux
                passes.append(evenement)
            else:
                futurs.append(creer(theme, titre, categorie, description, _date(aujourd_hui, 7 * (i - NB_PASSES + 1), jour, heure)))
        titre, categorie, description = modeles[0]
        debut = _date(aujourd_hui, 12, 1, 15)
        interdits["complet", theme] = creer(theme, f"{titre} (complet)", categorie, description, debut, capacite=1)
        interdits["annulé", theme] = creer(
            theme, f"{titre} (annulé)", categorie, description, debut, statut=Evenement.Statut.ANNULE)
        interdits["brouillon", theme] = creer(
            theme, f"{titre} (brouillon)", categorie, description, debut, statut=Evenement.Statut.BROUILLON)

    participations, favoris, consultations, attendus, reserves = [], [], [], {}, {}
    testes = utilisateurs[::2]
    remplisseur = utilisateurs[1]
    participations += [
        Participation(evenement=e, utilisateur=remplisseur) for (motif, _), e in interdits.items() if motif == "complet"
    ]
    for utilisateur in utilisateurs:
        gouts = alea.sample(list(THEMES), 2)
        for e in passes:
            aime = themes[e.pk] in gouts
            if alea.random() < (0.7 if aime else 0.08):
                participations.append(Participation(
                    evenement=e, utilisateur=utilisateur, present=alea.random() < presence[e.pk]))
            if alea.random() < (0.25 if aime else 0.03):
                favoris.append(Favori(evenement=e, utilisateur=utilisateur, created_at=e.date_evenement))
            if alea.random() < (0.5 if aime else 0.15):
                consultations.append(Consultation(
                    evenement=e, utilisateur=utilisateur, nombre=alea.randint(1, 5),
                    derniere_le=maintenant - timedelta(days=alea.randint(1, 120))))
        if utilisateur in testes:
            attendus[utilisateur.pk] = {
                e.pk for e in futurs if alea.random() < (0.85 if themes[e.pk] in gouts else 0.05)
            }
            deja = alea.choice([e for e in futurs if themes[e.pk] in gouts])
            attendus[utilisateur.pk].discard(deja.pk)
            reserves[utilisateur.pk] = deja.pk
            participations.append(Participation(evenement=deja, utilisateur=utilisateur))
        else:
            participations += [
                Participation(evenement=e, utilisateur=utilisateur) for e in futurs
                if alea.random() < (0.5 if themes[e.pk] in gouts else 0.04)
            ]
    Participation.objects.bulk_create(participations)
    Favori.objects.bulk_create(favoris)
    Consultation.objects.bulk_create(consultations)
    return {
        "admin": admin, "utilisateurs": utilisateurs, "testes": testes, "evenements": list(themes),
        "passes": passes, "futurs": futurs, "interdits": [e.pk for e in interdits.values()],
        "attendus": attendus, "reserves": reserves,
    }
