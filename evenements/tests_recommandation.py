from datetime import timedelta
from io import StringIO
from unittest import mock

import numpy as np
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from profils.models import FicheProfil
from users.models import User

from . import recommandation, semantique
from .models import Consultation, Evenement, EvenementEmbedding, Favori, Participation
from .tests import BaseEvenementTest, creer_evenement

C = Evenement.Categorie
S = Participation.Statut
WEB = "Créer une application web avec Python et Django"
CYBER = "Sécurité informatique, piratage et chiffrement des réseaux"
SPORT = "Tournoi de football et course à pied"


class BaseReco(BaseEvenementTest):
    def setUp(self):
        super().setUp()
        self.maintenant = timezone.now()

    def passe(self, titre, description, jours=20, **kwargs):
        return creer_evenement(
            titre=titre, description=description, date_evenement=self.maintenant - timedelta(days=jours),
            lieu="", **kwargs)

    def futur(self, titre, description, jours=10, **kwargs):
        return creer_evenement(
            titre=titre, description=description, date_evenement=self.maintenant + timedelta(days=jours),
            lieu="", **kwargs)

    def participer(self, evenement, utilisateur=None, present=True, statut=S.CONFIRMEE):
        return Participation.objects.create(
            evenement=evenement, utilisateur=utilisateur or self.alice, present=present, statut=statut)

    def membres(self, nombre):
        return [User.objects.create_user(
            email=f"m{i}@dochub.test", password=None, first_name="M", last_name=str(i)) for i in range(nombre)]

    def lignes(self, utilisateur=None, **kwargs):
        return recommandation.calculer(utilisateur or self.alice, **kwargs)["lignes"]

    def ids(self, utilisateur=None):
        return [l["id"] for l in self.lignes(utilisateur)]


class ProfilInteretTests(BaseReco):
    def test_participations_django_donnent_des_suggestions_django(self):
        self.participer(self.passe("Atelier Django", WEB))
        self.participer(self.passe("Formation Django", WEB, jours=40))
        sport = self.futur("Journée sportive", SPORT, categorie=C.SOCIAL)
        web = self.futur("Django avancé", WEB)
        lignes = self.lignes()
        self.assertEqual(lignes[0]["id"], web.pk)
        self.assertEqual(lignes[0]["raison"], "Recommandé car vous avez participé à « Atelier Django »")
        self.assertTrue(lignes[0]["personnelle"])
        self.assertFalse(next(l for l in lignes if l["id"] == sport.pk)["personnelle"])

    def test_inscription_sans_presence_n_est_pas_une_participation(self):
        self.participer(self.passe("Atelier Django", WEB), present=False)
        self.assertEqual(recommandation.interactions(self.alice), [])

    def test_ponderations(self):
        a, b, c = (self.passe(t, WEB, jours=0.001) for t in "ABC")
        self.participer(a)
        Favori.objects.create(evenement=b, utilisateur=self.alice)
        Consultation.objects.create(evenement=c, utilisateur=self.alice)
        poids = {i.evenement.titre: round(i.poids, 2) for i in recommandation.interactions(self.alice)}
        self.assertEqual(poids, {"A": 1.0, "B": 0.6, "C": 0.3})

    def test_une_seule_interaction_par_evenement(self):
        evenement = self.passe("A", WEB)
        self.participer(evenement)
        Favori.objects.create(evenement=evenement, utilisateur=self.alice)
        Consultation.objects.create(evenement=evenement, utilisateur=self.alice, nombre=50)
        self.assertEqual([i.type for i in recommandation.interactions(self.alice)], ["participation"])

    def test_decroissance_temporelle(self):
        self.assertAlmostEqual(
            recommandation.decroissance(self.maintenant - timedelta(days=90), self.maintenant), 0.5)
        Consultation.objects.create(
            evenement=self.passe("Ancien", SPORT, categorie=C.SOCIAL), utilisateur=self.alice,
            derniere_le=self.maintenant - timedelta(days=400))
        Consultation.objects.create(evenement=self.passe("Récent", CYBER), utilisateur=self.alice)
        self.futur("Journée sportive", SPORT, categorie=C.SOCIAL)
        cyber = self.futur("Protection contre le piratage", CYBER)
        lignes = self.lignes()
        self.assertEqual(lignes[0]["id"], cyber.pk)
        self.assertGreater(lignes[0]["contenu"], 2 * lignes[1]["contenu"])

    def test_favoris_et_consultations_influencent_le_profil(self):
        Favori.objects.create(evenement=self.passe("Conférence cyber", CYBER), utilisateur=self.alice)
        cyber = self.futur("Protection contre le piratage", CYBER)
        self.futur("Journée sportive", SPORT, categorie=C.SOCIAL)
        self.assertEqual(self.lignes()[0]["id"], cyber.pk)
        self.assertIn("est dans vos favoris", self.lignes()[0]["raison"])
        Favori.objects.all().delete()
        for titre in ("Cyber 1", "Cyber 2"):
            Consultation.objects.create(evenement=self.passe(titre, CYBER), utilisateur=self.alice)
        self.assertEqual(self.lignes()[0]["id"], cyber.pk)
        self.assertIn("consulté plusieurs événements proches", self.lignes()[0]["raison"])

    def test_un_evenement_ne_se_recommande_pas_lui_meme(self):
        futur = self.futur("Atelier Django", WEB)
        Consultation.objects.create(evenement=futur, utilisateur=self.alice)
        ligne = self.lignes()[0]
        self.assertEqual(ligne["contenu"], 0)
        self.assertFalse(ligne["personnelle"])


class ExclusionsTests(BaseReco):
    def test_passes_complets_annules_brouillons_reserves_exclus(self):
        self.participer(self.passe("Atelier Django", WEB))
        bon = self.futur("Django avancé", WEB)
        self.passe("Django hier", WEB, jours=1)
        self.participer(self.futur("Django complet", WEB, capacite=1), self.bob, present=False)
        self.futur("Django annulé", WEB, statut=Evenement.Statut.ANNULE)
        self.futur("Django brouillon", WEB, statut=Evenement.Statut.BROUILLON)
        for i, statut in enumerate((S.CONFIRMEE, S.LISTE_ATTENTE, S.PROPOSEE)):
            self.participer(self.futur(f"Django réservé {i}", WEB), present=False, statut=statut)
        self.assertEqual(self.ids(), [bon.pk])

    def test_cache_reverifie_les_places(self):
        self.participer(self.passe("Atelier Django", WEB))
        evenement = self.futur("Django avancé", WEB, capacite=1)
        self.assertEqual([l["id"] for l in recommandation.pour_vous(self.alice)], [evenement.pk])
        self.participer(evenement, self.bob, present=False)
        with mock.patch.object(recommandation, "calculer") as calculer:
            self.assertEqual(recommandation.pour_vous(self.alice), [])
            calculer.assert_not_called()


class CollaboratifTests(BaseReco):
    def test_co_participations_reelles(self):
        vecu = self.passe("Atelier Django", WEB)
        cible = self.futur("Course du campus", SPORT, categorie=C.SOCIAL)
        self.participer(vecu)
        membres = self.membres(4)
        for m in membres:
            self.participer(vecu, m)
            self.participer(cible, m, present=False)
        ligne = self.lignes()[0]
        self.assertAlmostEqual(ligne["collaboratif"], 4 / 6 * 0.5 ** (20 / 90), places=2)
        self.assertEqual(
            ligne["raison"], "Les participants de « Atelier Django » se sont aussi inscrits à cet événement")
        Participation.objects.filter(evenement=vecu, utilisateur__in=membres).update(present=False)
        self.assertEqual(self.lignes()[0]["collaboratif"], 0)

    def test_une_seule_personne_ne_suffit_pas(self):
        vecu = self.passe("Atelier Django", WEB)
        cible = self.futur("Course du campus", SPORT)
        self.participer(vecu)
        self.participer(vecu, self.bob)
        self.participer(cible, self.bob, present=False)
        self.assertEqual(self.lignes()[0]["collaboratif"], 0)

    def test_evenement_sans_historique_reste_recommande(self):
        self.participer(self.passe("Atelier Django", WEB))
        nouveau = self.futur("Django avancé", WEB)
        ligne = self.lignes()[0]
        self.assertEqual((ligne["id"], ligne["collaboratif"], ligne["popularite"]), (nouveau.pk, 0, 0))


class ScoreTests(BaseReco):
    def test_formule(self):
        vecu = self.passe("Atelier Django", WEB)
        self.participer(vecu)
        cible = self.futur("Django avancé", WEB)
        for m in self.membres(3):
            self.participer(vecu, m)
            self.participer(cible, m, present=False)
        l = self.lignes()[0]
        self.assertGreater(l["collaboratif"], 0)
        self.assertAlmostEqual(l["score"], 0.6 * l["contenu"] + 0.3 * l["collaboratif"] + 0.1 * l["popularite"], places=4)

    def test_diversification(self):
        self.participer(self.passe("Atelier Django", WEB))
        self.participer(self.passe("Conférence cyber", CYBER, jours=21, categorie=C.CONFERENCE))
        for i in range(4):
            self.futur(f"Django {i}", WEB)
        conference = self.futur("Conférence piratage", CYBER, categorie=C.CONFERENCE)
        sans = [l["id"] for l in self.lignes(nombre=2, avec_mmr=False)]
        avec = [l["id"] for l in self.lignes(nombre=2)]
        self.assertEqual(len(sans), 2)
        self.assertIn(conference.pk, avec)
        self.assertEqual(sans[0], avec[0])


class DemarrageAFroidTests(BaseReco):
    def test_selection_generale_sans_pretention(self):
        populaire = self.futur("Populaire", SPORT, jours=20)
        for m in self.membres(4):
            self.participer(populaire, m, present=False)
        self.futur("Proche", WEB, jours=3)
        lignes = recommandation.pour_vous(self.alice)
        self.assertEqual({l["raison"] for l in lignes}, {"Populaire : 4 inscrits", "Bientôt : dans 3 jours"})
        self.assertTrue(all(l["source"] == "general" for l in lignes))
        self.connecter(self.alice)
        rep = self.client.get(reverse("evenements:pour_vous"))
        self.assertContains(rep, 'data-origine="Sélection générale"')

    def test_interets_de_la_fiche_profil(self):
        FicheProfil.objects.create(utilisateur=self.alice, centres_interet=["Sécurité informatique"])
        self.futur("Journée sportive", SPORT, jours=2)
        cyber = self.futur("Conférence", CYBER, jours=25)
        ligne = self.lignes()[0]
        self.assertEqual((ligne["id"], ligne["source"]), (cyber.pk, "fiche"))
        self.assertIn("indiqué dans votre fiche profil", ligne["raison"])

    def test_passage_progressif_a_l_activite(self):
        for i in range(4):
            self.futur(f"Sport {i}", SPORT, categorie=C.SOCIAL)
        web = self.futur("Django avancé", WEB)
        self.assertFalse(any(l["personnelle"] for l in recommandation.pour_vous(self.alice)))
        with self.captureOnCommitCallbacks(execute=True):
            Consultation.objects.create(evenement=self.passe("Atelier Django", WEB), utilisateur=self.alice)
        lignes = recommandation.pour_vous(self.alice)
        self.assertEqual([l["personnelle"] for l in lignes], [True, False, False])
        self.assertEqual(lignes[0]["id"], web.pk)

    def test_aucun_evenement(self):
        self.connecter(self.alice)
        self.assertContains(self.client.get(reverse("evenements:pour_vous")), "Aucun événement à recommander")


@override_settings(EVENEMENTS_IA_ACTIVE=True)
class EmbeddingsTests(BaseReco):
    def stocker(self, evenement, vecteur):
        v = np.array(vecteur, dtype=np.float32)
        EvenementEmbedding.objects.create(
            evenement=evenement, vecteur=(v / np.linalg.norm(v)).tobytes(), modele=semantique.nom_modele(),
            empreinte=semantique.empreinte(evenement))

    def test_embeddings_existants_reutilises(self):
        vecu, proche, loin = self.passe("A", "x"), self.futur("B", "y"), self.futur("C", "z")
        for e, v in ((vecu, [1, 0]), (proche, [0.9, 0.1]), (loin, [0, 1])):
            self.stocker(e, v)
        self.participer(vecu)
        with mock.patch.object(semantique, "encoder") as encoder:
            resultat = recommandation.calculer(self.alice)
            encoder.assert_not_called()
        self.assertTrue(resultat["semantique"])
        self.assertEqual(resultat["lignes"][0]["id"], proche.pk)
        self.assertAlmostEqual(resultat["lignes"][0]["contenu"], 0.9 / np.hypot(0.9, 0.1), places=4)

    def test_embedding_manquant_calcule_en_arriere_plan(self):
        self.participer(self.passe("Atelier Django", WEB))
        futur = self.futur("Django avancé", WEB)
        with mock.patch.object(semantique, "preparer_en_arriere_plan") as preparer:
            resultat = recommandation.calculer(self.alice)
        self.assertIn(futur.pk, preparer.call_args.args[0])
        self.assertFalse(resultat["semantique"])
        self.assertEqual(resultat["lignes"][0]["id"], futur.pk)

    def test_erreur_du_modele_repli_lexical(self):
        self.participer(self.passe("Atelier Django", WEB))
        self.futur("Django avancé", WEB)
        with mock.patch.object(semantique, "pret", return_value=True), \
                mock.patch.object(semantique, "encoder", side_effect=RuntimeError("panne")), \
                self.assertLogs("evenements.semantique", "ERROR"):
            self.assertFalse(recommandation.calculer(self.alice)["semantique"])

    def test_texte_indexe_utilise_domaine_et_objectifs(self):
        texte = semantique.texte_evenement(self.futur("A", "B", domaine="Cyber", objectifs="Protéger", competences_visees="Linux"))
        for mot in ("Cyber", "Protéger", "Linux"):
            self.assertIn(mot, texte)


class CacheTests(BaseReco):
    def test_pas_de_recalcul_a_chaque_affichage(self):
        self.futur("Django", WEB)
        with mock.patch.object(recommandation, "calculer", wraps=recommandation.calculer) as calculer:
            recommandation.pour_vous(self.alice)
            recommandation.pour_vous(self.alice)
            self.assertEqual(calculer.call_count, 1)

    def test_invalidation(self):
        evenement = self.futur("Django", WEB)
        actions = [
            lambda: Favori.objects.create(evenement=evenement, utilisateur=self.alice),
            lambda: Consultation.objects.create(evenement=evenement, utilisateur=self.alice),
            lambda: self.participer(self.passe("Vécu", WEB)),
            lambda: evenement.save(),
            lambda: FicheProfil.objects.create(utilisateur=self.alice),
        ]
        with mock.patch.object(recommandation, "calculer", wraps=recommandation.calculer) as calculer:
            recommandation.pour_vous(self.alice)
            for i, action in enumerate(actions, start=2):
                with self.captureOnCommitCallbacks(execute=True):
                    action()
                recommandation.pour_vous(self.alice)
                self.assertEqual(calculer.call_count, i)

    def test_activite_d_un_autre_ne_change_rien(self):
        evenement = self.futur("Django", WEB)
        with mock.patch.object(recommandation, "calculer", wraps=recommandation.calculer) as calculer:
            recommandation.pour_vous(self.alice)
            with self.captureOnCommitCallbacks(execute=True):
                Favori.objects.create(evenement=evenement, utilisateur=self.bob)
            recommandation.pour_vous(self.alice)
            self.assertEqual(calculer.call_count, 1)


class SimilairesTests(BaseReco):
    def test_proches_sans_les_exclus(self):
        reference = self.futur("Atelier Django", WEB, domaine="Web")
        proche = self.futur("Django avancé", WEB, domaine="web")
        self.futur("Journée sportive", SPORT, categorie=C.SOCIAL)
        self.passe("Django hier", WEB)
        self.futur("Django annulé", WEB, statut=Evenement.Statut.ANNULE)
        self.participer(self.futur("Django complet", WEB, capacite=1), self.bob, present=False)
        self.participer(self.futur("Django réservé", WEB), present=False)
        lignes = recommandation.similaires(reference, self.alice)
        self.assertEqual([l["evenement"].pk for l in lignes], [proche.pk])
        self.assertEqual(lignes[0]["raison"], "Même domaine : web")
        self.assertEqual(len(recommandation.similaires(reference, self.bob)), 2)

    def test_page(self):
        reference = self.futur("Atelier Django", WEB)
        self.futur("Django avancé", WEB)
        self.connecter(self.alice)
        self.assertContains(self.client.get(reverse("evenements:detail", args=[reference.pk])),
                            reverse("evenements:similaires", args=[reference.pk]))
        self.assertContains(self.client.get(reverse("evenements:similaires", args=[reference.pk])), "Django avancé")


class PagesTests(BaseReco):
    def test_accueil_utilisateur_et_admin(self):
        self.connecter(self.alice)
        self.assertContains(self.client.get(reverse("users:dashboard")), reverse("evenements:pour_vous"))
        self.connecter(self.admin)
        self.assertNotContains(self.client.get(reverse("users:dashboard")), reverse("evenements:pour_vous"))

    def test_fragment_affiche_la_raison_et_les_actions(self):
        self.participer(self.passe("Atelier <b>Django</b>", WEB))
        futur = self.futur("Django avancé", WEB)
        self.connecter(self.alice)
        rep = self.client.get(reverse("evenements:pour_vous"))
        self.assertContains(rep, "vous avez participé à « Atelier &lt;b&gt;Django&lt;/b&gt; »")
        self.assertContains(rep, reverse("evenements:detail", args=[futur.pk]))
        self.assertContains(rep, reverse("evenements:favori", args=[futur.pk]))
        self.assertContains(rep, f'name="next" value="{reverse("users:dashboard")}"')
        self.assertContains(rep, 'data-origine="D&#x27;après votre activité"')

    def test_permissions(self):
        evenement = self.futur("Django", WEB)
        brouillon = self.futur("Secret", WEB, statut=Evenement.Statut.BROUILLON)
        urls = [reverse("evenements:pour_vous"), reverse("evenements:similaires", args=[evenement.pk])]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)
        self.connecter(self.alice)
        self.assertEqual(self.client.get(reverse("evenements:similaires", args=[brouillon.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("evenements:favori", args=[brouillon.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("evenements:favori", args=[evenement.pk])).status_code, 405)
        self.connecter(self.admin)
        self.assertEqual(self.client.get(urls[0]).status_code, 403)
        self.assertEqual(self.client.get(urls[1]).status_code, 200)
        self.assertEqual(self.client.post(reverse("evenements:favori", args=[evenement.pk])).status_code, 403)

    def test_historique_d_un_autre_jamais_utilise(self):
        self.participer(self.passe("Réunion privée de Bob", CYBER), self.bob)
        self.futur("Piratage", CYBER)
        self.connecter(self.alice)
        self.assertNotContains(self.client.get(reverse("evenements:pour_vous")), "Réunion privée de Bob")

    def test_panne_n_empeche_pas_les_pages(self):
        evenement = self.futur("Django", WEB)
        self.connecter(self.alice)
        with mock.patch.object(semantique, "espace", side_effect=RuntimeError("panne")), \
                self.assertLogs("evenements.views", "ERROR"):
            self.assertEqual(self.client.get(reverse("evenements:pour_vous")).status_code, 503)
            self.assertEqual(self.client.get(reverse("evenements:similaires", args=[evenement.pk])).status_code, 503)
            self.assertEqual(self.client.get(reverse("users:dashboard")).status_code, 200)
            self.assertEqual(self.client.get(reverse("evenements:detail", args=[evenement.pk])).status_code, 200)


class ActiviteTests(BaseReco):
    def test_consultation_dedoublonnee(self):
        evenement = self.futur("Django", WEB)
        self.connecter(self.alice)
        url = reverse("evenements:detail", args=[evenement.pk])
        self.client.get(url)
        self.client.get(url)
        ligne = Consultation.objects.get()
        self.assertEqual((ligne.utilisateur, ligne.nombre), (self.alice, 1))
        Consultation.objects.update(derniere_le=self.maintenant - timedelta(hours=1))
        self.client.get(url)
        ligne.refresh_from_db()
        self.assertEqual(ligne.nombre, 2)
        self.connecter(self.admin)
        self.client.get(url)
        self.assertEqual(Consultation.objects.count(), 1)

    def test_favori_bascule(self):
        evenement = self.futur("Django", WEB)
        self.connecter(self.alice)
        url = reverse("evenements:favori", args=[evenement.pk])
        rep = self.client.post(url, headers={"X-Requested-With": "fetch"})
        self.assertEqual(rep.json(), {"favori": True})
        self.assertContains(self.client.get(reverse("evenements:detail", args=[evenement.pk])), "Dans mes favoris</span>")
        self.assertRedirects(self.client.post(url, {"next": "https://pirate.test/"}),
                             reverse("evenements:detail", args=[evenement.pk]))
        self.assertFalse(Favori.objects.exists())

    def test_filtre_mes_favoris(self):
        choisi = self.futur("Django", WEB)
        self.futur("Sport", SPORT)
        autre = self.futur("Cyber", CYBER)
        Favori.objects.create(evenement=choisi, utilisateur=self.alice)
        Favori.objects.create(evenement=autre, utilisateur=self.bob)
        self.connecter(self.alice)
        rep = self.client.get(reverse("evenements:liste") + "?favoris=1")
        self.assertEqual([e.pk for e in rep.context["evenements"]], [choisi.pk])
        self.assertContains(rep, "Mes favoris")


class EvaluationTests(BaseReco):
    def evaluer(self, *args):
        sortie = StringIO()
        call_command("evaluer_recommandations", *args, stdout=sortie)
        return sortie.getvalue()

    def test_metriques_et_base_inchangee(self):
        sortie = self.evaluer("--utilisateurs=40")
        mesures = {l[:28].strip(): [float(x) for x in l[28:].split()] for l in sortie.splitlines()
                   if l.startswith(("Moteur", "Popularité", "Hasard"))}
        complet, sans_mmr = mesures["Moteur complet (avec MMR)"], mesures["Moteur sans MMR"]
        self.assertGreater(complet[0], 1.5 * mesures["Hasard"][0])
        self.assertGreater(complet[0], mesures["Popularité seule"][0])
        self.assertGreaterEqual(complet[1], 0.9)
        self.assertGreaterEqual(complet[0], sans_mmr[0] - 0.1)
        self.assertGreater(complet[2], sans_mmr[2])
        self.assertIn("réservés) : 0", sortie)
        self.assertFalse(Evenement.objects.exists())
        self.assertEqual(User.objects.count(), 3)

    def test_conserver_puis_supprimer(self):
        self.futur("Vrai événement", WEB)
        self.assertIn("Mot de passe", self.evaluer("--utilisateurs=10", "--conserver"))
        self.assertGreater(Evenement.objects.count(), 40)
        self.evaluer("--supprimer")
        self.assertEqual([e.titre for e in Evenement.objects.all()], ["Vrai événement"])
        self.assertEqual(User.objects.count(), 3)
