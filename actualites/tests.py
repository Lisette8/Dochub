from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from users.models import User
from users.testing import make_user

from .models import Actualite

from DocumentApp.models import Document

from unittest.mock import patch

import numpy as np
from django.test import override_settings

from actualites import semantique
from .models import ActualiteEmbedding

from actualites import llm, suggestions

from notifications.models import Notification

DESC = "Une description suffisamment longue pour passer la validation."
PUBLIE = Actualite.Statut.PUBLIE


def creer(titre="Titre valide", **kw):
    kw.setdefault("description", DESC)
    return Actualite.objects.create(titre=titre, **kw)


class ActualiteModelTest(TestCase):

    def test_valeurs_par_defaut(self):
        a = creer()
        self.assertEqual(a.statut, Actualite.Statut.BROUILLON)
        self.assertFalse(a.epinglee)

    def test_titre_trop_court(self):
        with self.assertRaises(ValidationError):
            Actualite(titre="ab", description=DESC).full_clean()

    def test_titre_sans_lettre(self):
        with self.assertRaises(ValidationError):
            Actualite(titre="12345", description=DESC).full_clean()

    def test_description_trop_courte(self):
        with self.assertRaises(ValidationError):
            Actualite(titre="Titre valide", description="court").full_clean()

    def test_brouillon_ne_peut_pas_etre_epingle(self):
        with self.assertRaises(ValidationError):
            Actualite(titre="Titre valide", description=DESC, epinglee=True).full_clean()

    def test_titre_unique_sans_tenir_compte_de_la_casse(self):
        creer("Mon titre")
        with self.assertRaises(ValidationError):
            Actualite(titre="MON TITRE", description=DESC).full_clean()


class InterfaceUtilisateurTest(TestCase):

    def setUp(self):
        self.client.force_login(make_user())

    def test_seules_les_actualites_publiees_sont_visibles(self):
        creer("Actualite publiee", statut=PUBLIE)
        creer("Actualite brouillon")
        r = self.client.get(reverse("actualites:liste"))
        self.assertContains(r, "Actualite publiee")
        self.assertNotContains(r, "Actualite brouillon")

    def test_recherche_par_mot_cle(self):
        creer("Hackathon annuel", statut=PUBLIE)
        creer("Rappel de rendu", statut=PUBLIE)
        r = self.client.get(reverse("actualites:liste"), {"q": "hackathon"})
        self.assertContains(r, "Hackathon annuel")
        self.assertNotContains(r, "Rappel de rendu")

    def test_filtre_par_categorie(self):
        creer("Une annonce", statut=PUBLIE, categorie=Actualite.Categorie.ANNONCE)
        creer("Un evenement", statut=PUBLIE, categorie=Actualite.Categorie.EVENEMENT)
        r = self.client.get(reverse("actualites:liste"), {"categorie": "ANNONCE"})
        self.assertContains(r, "Une annonce")
        self.assertNotContains(r, "Un evenement")

    def test_categorie_inconnue_est_ignoree(self):
        creer("Une annonce", statut=PUBLIE)
        r = self.client.get(reverse("actualites:liste"), {"categorie": "INVENTEE"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Une annonce")

    def test_detail_d_un_brouillon_renvoie_404(self):
        brouillon = creer("Actualite brouillon")
        r = self.client.get(reverse("actualites:detail", args=[brouillon.pk]))
        self.assertEqual(r.status_code, 404)

    def test_anonyme_redirige_vers_la_connexion(self):
        self.client.logout()
        r = self.client.get(reverse("actualites:liste"))
        self.assertEqual(r.status_code, 302)


class InterfaceAdminTest(TestCase):

    def setUp(self):
        self.admin = make_user(role=User.Role.ADMIN)
        self.client.force_login(self.admin)

    def test_creation(self):
        r = self.client.post(reverse("actualites:gestion_ajouter"), {
            "titre": "Nouvelle actualite",
            "description": DESC,
            "categorie": Actualite.Categorie.ANNONCE,
            "statut": Actualite.Statut.BROUILLON,
        })
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Actualite.objects.filter(titre="Nouvelle actualite").exists())

    def test_creation_refusee_si_titre_trop_court(self):
        r = self.client.post(reverse("actualites:gestion_ajouter"), {
            "titre": "ab",
            "description": DESC,
            "categorie": Actualite.Categorie.ANNONCE,
            "statut": Actualite.Statut.BROUILLON,
        })
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Actualite.objects.exists())

    def test_modification(self):
        a = creer()
        self.client.post(reverse("actualites:gestion_modifier", args=[a.pk]), {
            "titre": "Titre modifie",
            "description": DESC,
            "categorie": Actualite.Categorie.ANNONCE,
            "statut": Actualite.Statut.BROUILLON,
        })
        a.refresh_from_db()
        self.assertEqual(a.titre, "Titre modifie")

    def test_suppression(self):
        a = creer()
        self.client.post(reverse("actualites:gestion_supprimer", args=[a.pk]))
        self.assertFalse(Actualite.objects.filter(pk=a.pk).exists())

    def test_publier_puis_depublier(self):
        a = creer()
        url = reverse("actualites:gestion_publication", args=[a.pk])
        self.client.post(url)
        a.refresh_from_db()
        self.assertEqual(a.statut, PUBLIE)
        self.client.post(url)
        a.refresh_from_db()
        self.assertEqual(a.statut, Actualite.Statut.BROUILLON)

    def test_depublier_retire_l_epinglage(self):
        a = creer(statut=PUBLIE, epinglee=True)
        self.client.post(reverse("actualites:gestion_publication", args=[a.pk]))
        a.refresh_from_db()
        self.assertFalse(a.epinglee)

    def test_epingler_une_actualite_publiee(self):
        a = creer(statut=PUBLIE)
        self.client.post(reverse("actualites:gestion_epinglage", args=[a.pk]))
        a.refresh_from_db()
        self.assertTrue(a.epinglee)

    def test_epingler_un_brouillon_est_refuse(self):
        a = creer()
        self.client.post(reverse("actualites:gestion_epinglage", args=[a.pk]))
        a.refresh_from_db()
        self.assertFalse(a.epinglee)

    def test_publication_refuse_les_requetes_get(self):
        a = creer()
        r = self.client.get(reverse("actualites:gestion_publication", args=[a.pk]))
        self.assertEqual(r.status_code, 405)


class DroitsEtAccueilTest(TestCase):

    def test_utilisateur_normal_ne_peut_pas_gerer(self):
        self.client.force_login(make_user())
        a = creer()
        self.assertEqual(self.client.get(reverse("actualites:gestion_liste")).status_code, 403)
        r = self.client.post(reverse("actualites:gestion_publication", args=[a.pk]))
        self.assertEqual(r.status_code, 403)
        a.refresh_from_db()
        self.assertEqual(a.statut, Actualite.Statut.BROUILLON)

    def test_admin_voit_aussi_l_interface_utilisateur(self):
        self.client.force_login(make_user(role=User.Role.ADMIN))
        creer("Actualite publiee", statut=PUBLIE)
        r = self.client.get(reverse("actualites:liste"))
        self.assertContains(r, "Actualite publiee")

    def test_accueil_affiche_les_actualites_epinglees(self):
        self.client.force_login(make_user())
        creer("Actualite a la une", statut=PUBLIE, epinglee=True)
        creer("Actualite normale", statut=PUBLIE)
        r = self.client.get(reverse("users:dashboard"))
        self.assertContains(r, "Actualite a la une")
        self.assertNotContains(r, "Actualite normale")

    def test_accueil_limite_a_trois_actualites_epinglees(self):
        self.client.force_login(make_user())
        titres = ["Epingle numero 1", "Epingle numero 2", "Epingle numero 3", "Epingle numero 4"]
        for t in titres:
            creer(t, statut=PUBLIE, epinglee=True)
        r = self.client.get(reverse("users:dashboard"))
        affichees = sum(1 for t in titres if t in r.content.decode())
        self.assertEqual(affichees, 3)

class DocumentsAssociesTest(TestCase):

    def setUp(self):
        self.doc = Document.objects.create(titreDocument="Guide interne", descDocument="Un guide.")

    def test_admin_associe_un_document_a_une_actualite(self):
        self.client.force_login(make_user(role=User.Role.ADMIN))
        self.client.post(reverse("actualites:gestion_ajouter"), {
            "titre": "Actualite avec document",
            "description": DESC,
            "categorie": Actualite.Categorie.ANNONCE,
            "statut": Actualite.Statut.BROUILLON,
            "documents": [self.doc.pk],
        })
        a = Actualite.objects.get(titre="Actualite avec document")
        self.assertEqual(list(a.documents.all()), [self.doc])

    def test_le_detail_affiche_les_documents_associes(self):
        self.client.force_login(make_user())
        a = creer("Actualite publiee", statut=PUBLIE)
        a.documents.add(self.doc)
        r = self.client.get(reverse("actualites:detail", args=[a.pk]))
        self.assertContains(r, "Guide interne")

    def test_sans_document_pas_de_bloc(self):
        self.client.force_login(make_user())
        a = creer("Actualite publiee", statut=PUBLIE)
        r = self.client.get(reverse("actualites:detail", args=[a.pk]))
        self.assertNotContains(r, "Documents associés")

    def test_supprimer_l_actualite_garde_le_document(self):
        a = creer("Actualite publiee", statut=PUBLIE)
        a.documents.add(self.doc)
        a.delete()
        self.assertTrue(Document.objects.filter(pk=self.doc.pk).exists())

def faux_encodeur(textes):
    """Simule le modèle : « intelligence » et « robot » sont proches, le reste est ailleurs."""
    vecteurs = []
    for t in textes:
        t = t.lower()
        vecteurs.append([1.0, 0.0] if ("intelligence" in t or "robot" in t) else [0.0, 1.0])
    return np.array(vecteurs, dtype=np.float32)


@override_settings(EVENEMENTS_IA_ACTIVE=True)
class RechercheSemantiqueTest(TestCase):

    def setUp(self):
        self.client.force_login(make_user())
        self.ia = creer("Introduction a l intelligence artificielle", statut=PUBLIE)
        self.cantine = creer("Menu de la cantine", statut=PUBLIE)

    def test_une_actualite_publiee_est_indexee(self):
        with patch("actualites.semantique.encoder", side_effect=faux_encodeur):
            self.assertTrue(semantique.indexer_une(self.ia))
        self.assertTrue(ActualiteEmbedding.objects.filter(actualite=self.ia).exists())

    def test_un_brouillon_n_est_pas_indexe(self):
        brouillon = creer("Brouillon secret")
        with patch("actualites.semantique.encoder", side_effect=faux_encodeur):
            self.assertFalse(semantique.indexer_une(brouillon))
        self.assertFalse(ActualiteEmbedding.objects.filter(actualite=brouillon).exists())

    def test_depublier_retire_le_vecteur(self):
        with patch("actualites.semantique.encoder", side_effect=faux_encodeur):
            semantique.indexer_une(self.ia)
        self.ia.statut = Actualite.Statut.BROUILLON
        self.ia.save()
        self.assertFalse(ActualiteEmbedding.objects.filter(actualite=self.ia).exists())

    def test_la_recherche_par_le_sens_trouve_sans_mot_commun(self):
        with patch("actualites.semantique.encoder", side_effect=faux_encodeur):
            r = self.client.get(reverse("actualites:liste"), {"q": "robots", "sens": "1"})
        self.assertContains(r, "Introduction a l intelligence artificielle")
        self.assertNotContains(r, "Menu de la cantine")

    def test_sans_la_case_la_recherche_reste_par_mot_cle(self):
        r = self.client.get(reverse("actualites:liste"), {"q": "robots"})
        self.assertNotContains(r, "Introduction a l intelligence artificielle")

    def test_repli_sur_les_mots_cles_si_le_modele_est_indisponible(self):
        with patch("actualites.semantique.encoder", return_value=None):
            r = self.client.get(reverse("actualites:liste"), {"q": "cantine", "sens": "1"})
        self.assertContains(r, "recherche par le sens est indisponible")
        self.assertContains(r, "Menu de la cantine")

@override_settings(EVENEMENTS_IA_ACTIVE=True)
class SuggestionMotsClesTest(TestCase):

    def test_proposer_local_retourne_des_mots_cles_et_une_categorie(self):
        faux = lambda t: np.ones((len(t), 3), dtype=np.float32) / np.sqrt(3)
        with patch("actualites.semantique.encoder", side_effect=faux):
            r = suggestions.proposer_local(
                "Hackathon annuel", "Le hackathon aura lieu au departement informatique de la faculte."
            )
        self.assertTrue(r["mots_cles"])
        self.assertLessEqual(len(r["mots_cles"]), 5)
        self.assertIsNotNone(r["categorie"])
        self.assertEqual(r["source"], "local")

    def test_la_vue_est_reservee_aux_administrateurs(self):
        self.client.force_login(make_user())
        r = self.client.post(reverse("actualites:gestion_suggerer"), {"titre": "x" * 10, "description": "y" * 20})
        self.assertEqual(r.status_code, 403)

    def test_la_vue_renvoie_les_suggestions(self):
        self.client.force_login(make_user(role=User.Role.ADMIN))
        faux = {"mots_cles": ["hackathon"], "categorie": {"code": "EVENEMENT", "libelle": "Événement"}, "source": "llm"}
        with patch("actualites.suggestions.proposer", return_value=faux):
            r = self.client.post(reverse("actualites:gestion_suggerer"), {"titre": "Hackathon", "description": DESC})
        self.assertEqual(r.json()["mots_cles"], ["hackathon"])
        self.assertTrue(r.json()["disponible"])

    def test_la_vue_signale_l_indisponibilite(self):
        self.client.force_login(make_user(role=User.Role.ADMIN))
        with patch("actualites.suggestions.proposer", return_value=None):
            r = self.client.post(reverse("actualites:gestion_suggerer"), {"titre": "Hackathon", "description": DESC})
        self.assertFalse(r.json()["disponible"])

    def test_la_vue_refuse_les_requetes_get(self):
        self.client.force_login(make_user(role=User.Role.ADMIN))
        self.assertEqual(self.client.get(reverse("actualites:gestion_suggerer")).status_code, 405)

    def test_les_mots_cles_sont_normalises(self):
        a = Actualite(titre="Titre valide", description=DESC, mots_cles=" ia ,  ,robots ")
        a.full_clean()
        self.assertEqual(a.mots_cles, "ia, robots")

    def test_les_mots_cles_sont_affiches_et_recherchables(self):
        self.client.force_login(make_user())
        a = creer("Actualite avec mots", statut=PUBLIE, mots_cles="hackathon, equipe")
        detail = self.client.get(reverse("actualites:detail", args=[a.pk]))
        self.assertContains(detail, "hackathon")
        liste = self.client.get(reverse("actualites:liste"), {"q": "equipe"})
        self.assertContains(liste, "Actualite avec mots")


class SuggestionLLMTest(TestCase):

    def proposer(self, reponse):
        with patch("actualites.llm.configure", return_value=True), \
                patch("actualites.llm.demander", return_value=reponse):
            return suggestions.proposer_llm("Hackathon annuel", DESC)

    def test_reponse_valide(self):
        r = self.proposer('{"mots_cles": ["hackathon", "équipe", "Hackathon", "inscription"], "categorie": "EVENEMENT"}')
        self.assertEqual(r["mots_cles"], ["hackathon", "équipe", "inscription"])
        self.assertEqual(r["categorie"]["code"], "EVENEMENT")
        self.assertEqual(r["source"], "llm")

    def test_json_entoure_de_texte_est_accepte(self):
        r = self.proposer('<think>je réfléchis</think>Voici : {"mots_cles": ["ia"], "categorie": "ANNONCE"}')
        self.assertEqual(r["mots_cles"], ["ia"])

    def test_categorie_inconnue_est_ignoree(self):
        r = self.proposer('{"mots_cles": ["ia"], "categorie": "AUTRE"}')
        self.assertIsNone(r["categorie"])

    def test_reponse_inexploitable(self):
        self.assertIsNone(self.proposer("je ne sais pas"))

    def test_mots_cles_qui_ne_sont_pas_une_liste(self):
        self.assertIsNone(self.proposer('{"mots_cles": "ia", "categorie": "ANNONCE"}'))

    def test_service_indisponible_puis_repli_local(self):
        local = {"mots_cles": ["x"], "categorie": None, "source": "local"}
        with patch("actualites.llm.configure", return_value=True), \
                patch("actualites.llm.demander", side_effect=llm.LLMIndisponible("quota")), \
                patch("actualites.suggestions.proposer_local", return_value=local):
            self.assertEqual(suggestions.proposer("t", "d")["source"], "local")

    def test_sans_cle_aucun_appel(self):
        with patch("actualites.llm.configure", return_value=False), \
                patch("actualites.llm.demander") as appel:
            self.assertIsNone(suggestions.proposer_llm("Hackathon", DESC))
        appel.assert_not_called()

class NotificationPublicationTest(TestCase):

    def setUp(self):
        self.admin = make_user(role=User.Role.ADMIN)
        self.lecteur = make_user()

    def publier(self, actualite):
        actualite._publie_par = self.admin
        actualite.statut = PUBLIE
        with self.captureOnCommitCallbacks(execute=True):
            actualite.save()

    def recues(self, utilisateur):
        return Notification.objects.filter(utilisateur=utilisateur, titre__startswith="Nouvelle actualité")

    def test_la_publication_notifie_les_utilisateurs(self):
        a = creer("Hackathon annuel")
        self.publier(a)
        notif = self.recues(self.lecteur).get()
        self.assertIn("Hackathon annuel", notif.titre)
        self.assertEqual(notif.lien, reverse("actualites:detail", args=[a.pk]))
        self.assertEqual(notif.niveau, Notification.Niveau.INFO)

    def test_l_auteur_de_la_publication_n_est_pas_notifie(self):
        self.publier(creer("Actualite publiee"))
        self.assertFalse(self.recues(self.admin).exists())

    def test_un_brouillon_ne_notifie_personne(self):
        with self.captureOnCommitCallbacks(execute=True):
            creer("Brouillon secret")
        self.assertFalse(self.recues(self.lecteur).exists())

    def test_une_republication_ne_notifie_pas_deux_fois(self):
        a = creer("Actualite publiee")
        self.publier(a)
        a.statut = Actualite.Statut.BROUILLON
        a.save()
        self.publier(a)
        self.assertEqual(self.recues(self.lecteur).count(), 1)

    def test_un_compte_bloque_n_est_pas_notifie(self):
        bloque = make_user(statut=User.Statut.BLOQUE)
        self.publier(creer("Actualite publiee"))
        self.assertFalse(self.recues(bloque).exists())

    def test_le_bouton_publier_notifie(self):
        self.client.force_login(self.admin)
        a = creer("Actualite a publier")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("actualites:gestion_publication", args=[a.pk]))
        self.assertEqual(self.recues(self.lecteur).count(), 1)
        self.assertFalse(self.recues(self.admin).exists())
