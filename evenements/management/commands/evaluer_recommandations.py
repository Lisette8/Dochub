import random
import secrets
from statistics import mean

from django.db import transaction
from django.core.management.base import BaseCommand, CommandError

from evenements import donnees_factices, recommandation, semantique
from evenements.models import Evenement
from users.models import User

K = 5


class Command(BaseCommand):
    help = "Évalue les recommandations (IA-02) sur des données factices : Precision@5, Hit-rate@5 et règles d'exclusion."

    def add_arguments(self, parser):
        parser.add_argument("--graine", type=int, default=42)
        parser.add_argument("--utilisateurs", type=int, default=60)
        parser.add_argument("--conserver", action="store_true", help="Garde les données factices dans la base.")
        parser.add_argument("--supprimer", action="store_true", help="Supprime les données factices conservées.")

    def handle(self, *args, **options):
        if options["supprimer"]:
            evenements, comptes = donnees_factices.supprimer()
            self.stdout.write(self.style.SUCCESS(f"{evenements} événements et {comptes} comptes factices supprimés."))
            return
        if options["utilisateurs"] < 10:
            raise CommandError("Il faut au moins 10 utilisateurs.")
        if User.objects.filter(email__endswith=f"@{donnees_factices.DOMAINE}").exists():
            raise CommandError("Des données factices existent déjà : lancez d'abord la commande avec --supprimer.")
        mot_de_passe = f"Aa-{secrets.token_urlsafe(9)}" if options["conserver"] else None
        with transaction.atomic():
            donnees = donnees_factices.generer(options["graine"], options["utilisateurs"], mot_de_passe)
            self.evaluer(donnees, options["graine"])
            if not options["conserver"]:
                transaction.set_rollback(True)
        if options["conserver"]:
            recommandation.invalider()
            self.stdout.write(f"Compte utilisateur : {donnees['testes'][0].email}")
            self.stdout.write(f"Compte administrateur : {donnees['admin'].email}")
            self.stdout.write(f"Mot de passe : {mot_de_passe}")
        else:
            self.stdout.write("Données factices annulées : la base n'a pas changé.")

    def evaluer(self, donnees, graine):
        evenements = Evenement.objects.filter(pk__in=donnees["evenements"])
        indexes = semantique.indexer(evenements)
        moyen = f"embeddings {semantique.nom_modele()}" if indexes else "comparaison par mots (modèle indisponible)"
        alea = random.Random(graine)
        resultats = {nom: [] for nom in ("Moteur complet (avec MMR)", "Moteur sans MMR", "Popularité seule", "Hasard")}
        categories = {e.pk: e.categorie for e in evenements}
        erreurs = 0
        for utilisateur in donnees["testes"]:
            complet = [l["id"] for l in recommandation.calculer(utilisateur, K, parmi=donnees["evenements"])["lignes"]]
            sans_mmr = recommandation.calculer(utilisateur, 100, avec_mmr=False, parmi=donnees["evenements"])["lignes"]
            identifiants = [l["id"] for l in sans_mmr]
            populaires = [l["id"] for l in sorted(sans_mmr, key=lambda l: (-l["popularite"], l["id"]))]
            interdits = {*donnees["interdits"], *(e.pk for e in donnees["passes"]), donnees["reserves"][utilisateur.pk]}
            erreurs += len(interdits & {*complet, *identifiants})
            attendus = donnees["attendus"][utilisateur.pk]
            for nom, liste in zip(resultats, (complet, identifiants[:K], populaires[:K],
                                              alea.sample(identifiants, min(K, len(identifiants))))):
                bons = len(attendus & set(liste))
                resultats[nom].append((bons / K, bons > 0, len({categories[pk] for pk in liste})))
        self.stdout.write(f"{len(donnees['testes'])} utilisateurs évalués · {moyen}")
        self.stdout.write(f"{'Méthode':<28}{'Precision@5':>12}{'Hit-rate@5':>12}{'Catégories':>12}")
        self.mesures = {}
        for nom, lignes in resultats.items():
            precision, reussite, diversite = (mean(float(l[i]) for l in lignes) for i in range(3))
            self.mesures[nom] = precision, reussite, diversite
            self.stdout.write(f"{nom:<28}{precision:>12.3f}{reussite:>12.3f}{diversite:>12.2f}")
        self.stdout.write(f"Événements interdits recommandés (complets, passés, annulés, brouillons, réservés) : {erreurs}")
        if erreurs:
            raise CommandError("Des événements interdits ont été recommandés.")
