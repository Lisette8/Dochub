import os
from datetime import timedelta
from unittest import skipUnless

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from evenements.models import Evenement, Notification, Participation
from profils.models import FicheProfil
from users.models import User
from users.testing import make_password

from . import coherence, historique, service, technique
from .clarification import analyser_reponse
from .models import (
    AlerteTechnique, AnalyseInscription, Critere, EvaluationParticipant, JournalAudit, RectificationEvaluation,
    TentativeInscription,
)

S = Participation.Statut
A = AnalyseInscription


def creer_hackathon(createur, **kwargs):
    debut = kwargs.pop("debut", timezone.now() + timedelta(days=5))
    valeurs = {
        "titre": "Hackathon Cybersécurité",
        "description": "Deux jours pour sécuriser une application web et détecter des vulnérabilités en équipe.",
        "categorie": Evenement.Categorie.HACKATHON,
        "domaine": "Cybersécurité",
        "competences_visees": "sécurité réseau, tests d'intrusion, cryptographie",
        "objectifs": "Identifier et corriger des failles de sécurité",
        "date_evenement": debut,
        "date_fin": debut + timedelta(hours=8),
        "lieu": "Lab 3",
        "capacite": 50,
        "statut": Evenement.Statut.PUBLIE,
        "cree_par": createur,
    }
    valeurs.update(kwargs)
    return Evenement.objects.create(**valeurs)


def fiche_medicale(utilisateur, **kwargs):
    valeurs = {
        "titre": "Médecin urgentiste",
        "domaine_principal": "Médecine",
        "domaines_secondaires": ["Cardiologie"],
        "competences_techniques": ["Diagnostic clinique", "Échographie", "Réanimation"],
        "formations": [{"diplome": "Doctorat en médecine", "domaine": "Médecine générale", "etablissement": "Faculté"}],
        "experiences": [{"poste": "Médecin urgentiste", "organisation": "CHU", "description": "Prise en charge des urgences"}],
        "centres_interet": ["Course à pied"],
    }
    valeurs.update(kwargs)
    return FicheProfil.objects.create(utilisateur=utilisateur, **valeurs)


class BaseDetecteurTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        mdp = make_password()
        cls.admin = User.objects.create_user(email="organisatrice@ih.test", password=mdp, first_name="Nadia",
                                             last_name="Ben Salem", role=User.Role.ADMIN)
        cls.autre_admin = User.objects.create_user(email="autre@ih.test", password=mdp, first_name="Skander",
                                                   last_name="Mejri", role=User.Role.ADMIN)
        cls.medecin = User.objects.create_user(email="medecin@ih.test", password=mdp, first_name="Malek",
                                               last_name="Zouari")
        cls.curieuse = User.objects.create_user(email="curieuse@ih.test", password=mdp, first_name="Olfa",
                                                last_name="Jebali")
        cls.sans_fiche = User.objects.create_user(email="vide@ih.test", password=mdp, first_name="Anis",
                                                  last_name="Karray")

    def setUp(self):
        cache.clear()
        self.evt = creer_hackathon(self.admin)

    def inscrire(self, utilisateur, evenement=None, **extra):
        self.client.force_login(utilisateur)
        return self.client.post(reverse("evenements:inscription", args=[(evenement or self.evt).pk]), **extra)

    def participation(self, utilisateur, evenement=None):
        return Participation.objects.get(utilisateur=utilisateur, evenement=evenement or self.evt)


class CoherenceTests(BaseDetecteurTest):
    def test_medecin_sans_objectif_recoit_une_question_sans_rejet(self):
        fiche_medicale(self.medecin)
        self.inscrire(self.medecin)
        participation = self.participation(self.medecin)
        self.assertEqual(participation.statut, S.CONFIRMEE)
        analyse = participation.analyse_ia
        self.assertEqual(analyse.coherence, A.Coherence.A_CLARIFIER)
        self.assertEqual(analyse.clarification, A.Clarification.PROPOSEE)
        self.assertIn("Médecine", analyse.question)
        self.assertIn("Cybersécurité", analyse.question)
        self.assertEqual(analyse.traitement, A.Traitement.A_TRAITER)
        rep = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertContains(rep, "Question facultative")
        self.assertContains(rep, "Pourriez-vous nous expliquer votre objectif")

    def test_objectif_d_apprentissage_pris_en_compte(self):
        fiche_medicale(self.medecin, apprentissages=["Cybersécurité", "Python"],
                       objectifs="Comprendre la sécurité informatique pour protéger les données de santé.")
        self.inscrire(self.medecin)
        analyse = self.participation(self.medecin).analyse_ia
        self.assertIn(analyse.coherence, [A.Coherence.ELEVEE, A.Coherence.PERTINENTE])
        self.assertEqual(analyse.clarification, A.Clarification.AUCUNE)
        self.assertEqual(analyse.question, "")
        self.assertIn("objectifs", analyse.coherence_details["explication"])
        rep = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertNotContains(rep, "Question facultative")

    def test_projet_interdisciplinaire_reconnu(self):
        fiche_medicale(self.medecin, projets=[{
            "titre": "Protection des dossiers patients",
            "description": "Chiffrement des données médicales et contrôle d'accès",
            "technologies": ["Cryptographie"],
        }])
        resultat = coherence.analyser(self.medecin.fiche_profil, self.evt)
        self.assertIn(resultat["etat"], [coherence.ELEVEE, coherence.PERTINENTE])
        self.assertTrue(any(f["cle"] == "projet" for f in resultat["facteurs"]))

    def test_sans_fiche_parcours_normal_et_informations_insuffisantes(self):
        rep = self.inscrire(self.sans_fiche)
        self.assertEqual(rep.status_code, 302)
        participation = self.participation(self.sans_fiche)
        self.assertEqual(participation.statut, S.CONFIRMEE)
        analyse = participation.analyse_ia
        self.assertEqual(analyse.coherence, A.Coherence.INSUFFISANTE)
        self.assertIn("Aucune fiche profil", analyse.coherence_details["manquants"])
        self.assertEqual(analyse.risque, A.Risque.FAIBLE)
        detail = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertContains(detail, "Compléter ma fiche")

    def test_fiche_incomplete_reste_autorisee(self):
        FicheProfil.objects.create(utilisateur=self.curieuse, centres_interet=["Lecture"])
        self.inscrire(self.curieuse)
        participation = self.participation(self.curieuse)
        self.assertEqual(participation.statut, S.CONFIRMEE)
        self.assertEqual(participation.analyse_ia.coherence, A.Coherence.INSUFFISANTE)

    def test_reponse_courte_avec_fautes_comprise(self):
        fiche_medicale(self.medecin)
        self.inscrire(self.medecin)
        rep = self.client.post(reverse("detecteur:repondre", args=[self.evt.pk]),
                               {"reponse": "jveu aprendre la cyber securiter pr proteger les donné patient"})
        self.assertRedirects(rep, reverse("evenements:detail", args=[self.evt.pk]), fetch_redirect_response=False)
        analyse = AnalyseInscription.objects.get(participation__utilisateur=self.medecin)
        self.assertEqual(analyse.clarification, A.Clarification.REPONDUE)
        self.assertIn(analyse.coherence, [A.Coherence.ELEVEE, A.Coherence.PERTINENTE])
        self.assertTrue(analyse.coherence_details["reponse"]["pertinente"])
        self.assertIn("Apprendre ou se former", analyse.coherence_details["reponse"]["intentions"])

    def test_reponse_tres_courte_pertinente(self):
        reference = coherence.texte_evenement(self.evt)
        from . import texte
        resultat = analyser_reponse("apprendre la cybersécurité", reference, texte.termes(reference),
                                    texte.domaines_cites(reference))
        self.assertTrue(resultat["pertinente"])

    def test_forme_de_la_reponse_sans_influence(self):
        reference = coherence.texte_evenement(self.evt)
        from . import texte
        termes, domaines = texte.termes(reference), texte.domaines_cites(reference)
        soignee = analyser_reponse("Je souhaite vivement apprendre la cybersécurité, merci beaucoup !", reference, termes, domaines)
        abrupte = analyser_reponse("apprendre cybersecurite", reference, termes, domaines)
        self.assertEqual(soignee["pertinente"], abrupte["pertinente"])
        self.assertEqual(soignee["score"], abrupte["score"])

    def test_reponse_sans_lien_ne_penalise_pas(self):
        fiche_medicale(self.medecin)
        self.inscrire(self.medecin)
        self.client.post(reverse("detecteur:repondre", args=[self.evt.pk]), {"reponse": "Mon ami m'a inscrit"})
        analyse = AnalyseInscription.objects.get(participation__utilisateur=self.medecin)
        self.assertEqual(analyse.coherence, A.Coherence.A_CLARIFIER)
        self.assertEqual(self.participation(self.medecin).statut, S.CONFIRMEE)

    def test_ignorer_la_question(self):
        fiche_medicale(self.medecin)
        self.inscrire(self.medecin)
        self.client.post(reverse("detecteur:ignorer", args=[self.evt.pk]))
        analyse = AnalyseInscription.objects.get(participation__utilisateur=self.medecin)
        self.assertEqual(analyse.clarification, A.Clarification.IGNOREE)
        rep = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertNotContains(rep, "Question facultative")

    def test_aucune_inference_sensible_dans_le_resultat(self):
        fiche_medicale(self.medecin)
        resultat = coherence.analyser(self.medecin.fiche_profil, self.evt)
        texte_resultat = str(resultat).lower()
        for mot in ("honnête", "moral", "religion", "origine", "personnalité", "santé mentale"):
            self.assertNotIn(mot, texte_resultat)


class TechniqueTests(BaseDetecteurTest):
    def _tentatives(self, utilisateur, n, intervalle, evenement=None, action=TentativeInscription.Action.INSCRIPTION,
                    succes=True, reseau="r1"):
        depart = timezone.now() - timedelta(seconds=intervalle * n)
        objets = []
        for i in range(n):
            t = TentativeInscription.objects.create(utilisateur=utilisateur, evenement=evenement or self.evt,
                                                    action=action, succes=succes, empreinte_reseau=reseau)
            TentativeInscription.objects.filter(pk=t.pk).update(cree_le=depart + timedelta(seconds=intervalle * i))
            t.refresh_from_db()
            objets.append(t)
        return objets

    def test_inscriptions_rapides_repetitives_generent_une_alerte_explicable(self):
        tentatives = self._tentatives(self.medecin, 8, 2)
        nouvelles = technique.evaluer(tentatives[-1])
        regles = {a.regle for a in nouvelles}
        self.assertIn("rafale", regles)
        self.assertIn("cadence", regles)
        cadence = AlerteTechnique.objects.get(regle="cadence")
        self.assertEqual(cadence.gravite, AlerteTechnique.Gravite.ELEVEE)
        self.assertGreaterEqual(cadence.nb_tentatives, 6)
        self.assertLessEqual(cadence.details["variation"], 0.15)
        self.assertTrue(0 < cadence.confiance <= 0.95)
        self.assertLess(cadence.periode_debut, cadence.periode_fin)
        resultat = technique.analyser(self.medecin.pk, self.evt.pk)
        self.assertEqual(resultat["etat"], "ELEVE")
        self.assertTrue(resultat["facteurs"])

    def test_rythme_humain_irregulier_sans_alerte_cadence(self):
        depart = timezone.now() - timedelta(minutes=30)
        dernier = None
        for decalage in (0, 40, 170, 300, 610, 900):
            t = TentativeInscription.objects.create(utilisateur=self.medecin, evenement=self.evt,
                                                    action=TentativeInscription.Action.INSCRIPTION)
            TentativeInscription.objects.filter(pk=t.pk).update(cree_le=depart + timedelta(seconds=decalage))
            t.refresh_from_db()
            dernier = t
        self.assertEqual(technique.evaluer(dernier), [])

    def test_boucle_par_les_vues_alerte_sans_blocage(self):
        self.client.force_login(self.curieuse)
        for _ in range(3):
            self.client.post(reverse("evenements:inscription", args=[self.evt.pk]))
            self.client.post(reverse("evenements:desinscription", args=[self.evt.pk]))
        self.assertTrue(AlerteTechnique.objects.filter(utilisateur=self.curieuse, regle="rafale").exists())
        self.assertTrue(AlerteTechnique.objects.filter(utilisateur=self.curieuse, regle="bascule").exists())
        self.client.post(reverse("evenements:inscription", args=[self.evt.pk]))
        participation = self.participation(self.curieuse)
        self.assertEqual(participation.statut, S.CONFIRMEE)
        analyse = participation.analyse_ia
        self.assertIn(analyse.risque, [A.Risque.INHABITUEL, A.Risque.ELEVE])
        self.assertEqual(analyse.traitement, A.Traitement.A_TRAITER)

    def test_meme_reseau_sans_fraude_automatique(self):
        for i in range(12):
            u = User.objects.create_user(email=f"etudiant{i}@univ.test", password=make_password(), first_name=f"E{i}")
            self.inscrire(u, REMOTE_ADDR="196.203.10.1")
        self.assertEqual(AlerteTechnique.objects.count(), 0)
        analyses = AnalyseInscription.objects.filter(participation__evenement=self.evt)
        self.assertEqual(analyses.count(), 12)
        self.assertFalse(analyses.exclude(risque=A.Risque.FAIBLE).exists())
        self.assertFalse(Participation.objects.filter(evenement=self.evt).exclude(statut=S.CONFIRMEE).exists())
        derniere = analyses.order_by("-pk").first()
        self.assertTrue(any("Réseau partagé" in c for c in derniere.risque_details["contexte"]))

    def test_adresse_ip_jamais_stockee_en_clair(self):
        self.inscrire(self.curieuse, REMOTE_ADDR="196.203.10.1")
        tentative = TentativeInscription.objects.get(utilisateur=self.curieuse)
        self.assertNotIn("196.203", tentative.empreinte_reseau)
        self.assertEqual(len(tentative.empreinte_reseau), 32)

    def test_afflux_automatise_sur_un_evenement(self):
        depart = timezone.now() - timedelta(seconds=40)
        dernier = None
        for i in range(32):
            u = User.objects.create_user(email=f"bot{i}@x.test", password=make_password())
            t = TentativeInscription.objects.create(utilisateur=u, evenement=self.evt,
                                                    action=TentativeInscription.Action.INSCRIPTION)
            TentativeInscription.objects.filter(pk=t.pk).update(cree_le=depart + timedelta(seconds=i))
            t.refresh_from_db()
            dernier = t
        nouvelles = technique.evaluer(dernier)
        alerte = next(a for a in nouvelles if a.regle == "evenement")
        self.assertIsNone(alerte.utilisateur)
        self.assertEqual(alerte.details["nb_comptes"], 32)
        self.assertEqual(technique.analyser(dernier.utilisateur_id, self.evt.pk)["etat"], "ELEVE")

    def test_serie_d_echecs(self):
        tentatives = self._tentatives(self.medecin, 5, 10, succes=False)
        nouvelles = technique.evaluer(tentatives[-1])
        self.assertIn("echecs", {a.regle for a in nouvelles})

    @override_settings(DETECTEUR_REGLES={"rafale": {"seuil": 20}})
    def test_seuils_configurables(self):
        tentatives = self._tentatives(self.medecin, 8, 20)
        self.assertNotIn("rafale", {a.regle for a in technique.evaluer(tentatives[-1])})

    def test_alertes_fusionnees(self):
        tentatives = self._tentatives(self.medecin, 6, 5)
        technique.evaluer(tentatives[-1])
        technique.evaluer(tentatives[-1])
        self.assertEqual(AlerteTechnique.objects.filter(regle="rafale").count(), 1)

    def test_panne_ne_bloque_pas_l_inscription(self):
        from unittest import mock
        with mock.patch("detecteur.technique.evaluer", side_effect=RuntimeError("panne")), \
             mock.patch("detecteur.coherence.analyser", side_effect=RuntimeError("panne")), \
             self.assertLogs("detecteur", level="ERROR"):
            rep = self.inscrire(self.curieuse)
        self.assertEqual(rep.status_code, 302)
        self.assertEqual(self.participation(self.curieuse).statut, S.CONFIRMEE)


class PermissionsTests(BaseDetecteurTest):
    def setUp(self):
        super().setUp()
        fiche_medicale(self.medecin)
        self.inscrire(self.medecin)
        self.p = self.participation(self.medecin)

    def test_admin_non_organisateur_refuse(self):
        self.client.force_login(self.autre_admin)
        self.assertEqual(self.client.get(reverse("detecteur:detail", args=[self.p.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("detecteur:decision", args=[self.p.pk]),
                                          {"decision": "ACCEPTEE"}).status_code, 403)
        rep = self.client.get(reverse("detecteur:revue"))
        self.assertNotContains(rep, "Malek Zouari")

    def test_utilisateur_simple_refuse(self):
        self.client.force_login(self.curieuse)
        self.assertEqual(self.client.get(reverse("detecteur:revue")).status_code, 403)
        self.assertEqual(self.client.get(reverse("detecteur:detail", args=[self.p.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("detecteur:evaluation", args=[self.p.pk])).status_code, 403)

    def test_participant_ne_voit_pas_son_analyse_ni_celle_des_autres(self):
        self.client.force_login(self.medecin)
        self.assertEqual(self.client.get(reverse("detecteur:detail", args=[self.p.pk])).status_code, 403)
        self.client.force_login(self.curieuse)
        self.assertEqual(self.client.post(reverse("detecteur:repondre", args=[self.evt.pk]),
                                          {"reponse": "test"}).status_code, 404)
        rep = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertNotContains(rep, "Diagnostic clinique")
        self.assertNotContains(rep, "Cohérence")

    def test_organisateur_et_co_organisateur_autorises(self):
        self.client.force_login(self.admin)
        rep = self.client.get(reverse("detecteur:detail", args=[self.p.pk]))
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, "Adéquation profil / événement")
        self.assertContains(rep, "Historique de participation")
        self.assertContains(rep, "Risque technique")
        self.assertTrue(JournalAudit.objects.filter(action=JournalAudit.Action.CONSULTATION, acteur=self.admin).exists())
        self.evt.co_organisateurs.add(self.autre_admin)
        self.client.force_login(self.autre_admin)
        self.assertEqual(self.client.get(reverse("detecteur:detail", args=[self.p.pk])).status_code, 200)

    def test_revue_filtres_et_tri(self):
        self.client.force_login(self.admin)
        rep = self.client.get(reverse("detecteur:revue"), {
            "evenement": self.evt.pk, "coherence": "A_CLARIFIER", "statut": "actives", "tri": "coherence_basse",
        })
        self.assertContains(rep, "Malek Zouari")
        rep = self.client.get(reverse("detecteur:revue"), {"coherence": "ELEVEE"})
        self.assertNotContains(rep, "Malek Zouari")
        rep = self.client.get(reverse("detecteur:revue"), {"alerte": "oui"})
        self.assertNotContains(rep, "Malek Zouari")


class DecisionTests(BaseDetecteurTest):
    def setUp(self):
        super().setUp()
        fiche_medicale(self.medecin)
        self.inscrire(self.medecin)
        self.p = self.participation(self.medecin)
        self.client.force_login(self.admin)

    def test_aucune_decision_automatique(self):
        analyse = self.p.analyse_ia
        self.assertEqual(analyse.traitement, A.Traitement.A_TRAITER)
        self.assertIsNone(analyse.decide_par)
        self.assertEqual(self.p.statut, S.CONFIRMEE)

    def test_refus_exige_un_motif_puis_trace(self):
        self.client.post(reverse("detecteur:decision", args=[self.p.pk]), {"decision": "REFUSEE", "motif": ""})
        self.p.refresh_from_db()
        self.assertEqual(self.p.statut, S.CONFIRMEE)
        self.client.post(reverse("detecteur:decision", args=[self.p.pk]),
                         {"decision": "REFUSEE", "motif": "Places réservées aux étudiants du parcours sécurité"})
        self.p.refresh_from_db()
        self.assertEqual(self.p.statut, S.ANNULEE)
        analyse = AnalyseInscription.objects.get(participation=self.p)
        self.assertEqual(analyse.traitement, A.Traitement.REFUSEE)
        self.assertEqual(analyse.decide_par, self.admin)
        entree = JournalAudit.objects.get(action=JournalAudit.Action.DECISION)
        self.assertIn("étudiants", entree.motif)

    def test_acceptation(self):
        self.client.post(reverse("detecteur:decision", args=[self.p.pk]), {"decision": "ACCEPTEE"})
        analyse = AnalyseInscription.objects.get(participation=self.p)
        self.assertEqual(analyse.traitement, A.Traitement.ACCEPTEE)
        self.p.refresh_from_db()
        self.assertEqual(self.p.statut, S.CONFIRMEE)

    def test_demande_de_precisions(self):
        self.client.post(reverse("detecteur:precisions", args=[self.p.pk]),
                         {"question": "Quel est votre lien avec la sécurité ?"})
        analyse = AnalyseInscription.objects.get(participation=self.p)
        self.assertEqual(analyse.traitement, A.Traitement.PRECISIONS)
        self.assertTrue(Notification.objects.filter(destinataire=self.medecin, type=Notification.Type.PRECISIONS).exists())
        self.client.force_login(self.medecin)
        rep = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertContains(rep, "Question de l'organisateur")
        self.assertNotContains(rep, "Ne pas répondre")
        self.client.post(reverse("detecteur:repondre", args=[self.evt.pk]), {"reponse": "Je veux me reconvertir"})
        analyse.refresh_from_db()
        self.assertEqual(analyse.traitement, A.Traitement.A_TRAITER)
        self.assertEqual(analyse.reponse, "Je veux me reconvertir")

    def test_examen_alerte(self):
        alerte = AlerteTechnique.objects.create(
            evenement=self.evt, utilisateur=self.medecin, regle="rafale", gravite="MOYENNE", confiance=0.7,
            nb_tentatives=6, periode_debut=timezone.now(), periode_fin=timezone.now(),
        )
        self.client.post(reverse("detecteur:examiner_alerte", args=[alerte.pk]), {"statut": "CLASSEE"})
        alerte.refresh_from_db()
        self.assertEqual(alerte.statut, AlerteTechnique.Statut.CLASSEE)
        self.assertEqual(alerte.examinee_par, self.admin)
        self.client.force_login(self.autre_admin)
        self.assertEqual(self.client.post(reverse("detecteur:examiner_alerte", args=[alerte.pk]),
                                          {"statut": "EXAMINEE"}).status_code, 403)


class EvaluationTests(BaseDetecteurTest):
    def setUp(self):
        super().setUp()
        passe = timezone.now() - timedelta(days=10)
        self.passe = creer_hackathon(self.admin, titre="Atelier sécurité", debut=passe)
        self.p = Participation.objects.create(evenement=self.passe, utilisateur=self.medecin, present=True)
        self.url = reverse("detecteur:evaluation", args=[self.p.pk])

    def donnees(self, **kwargs):
        valeurs = {
            "respect_reglement": "OUI", "respect_consignes": "OUI", "participation_activites": "OUI",
            "contribution_collective": "NA", "incident_description": "", "commentaire": "",
        }
        valeurs.update(kwargs)
        return valeurs

    def test_creation_puis_rectification_historisee(self):
        self.client.force_login(self.admin)
        self.client.post(self.url, self.donnees(respect_consignes="NON", commentaire="Consignes non suivies"))
        evaluation = EvaluationParticipant.objects.get(participation=self.p)
        self.assertEqual(evaluation.respect_consignes, Critere.NON)
        rep = self.client.post(self.url, self.donnees(respect_consignes="OUI"))
        self.assertEqual(rep.status_code, 200)
        evaluation.refresh_from_db()
        self.assertEqual(evaluation.respect_consignes, Critere.NON)
        self.client.post(self.url, self.donnees(respect_consignes="OUI", motif_rectification="Erreur de saisie"))
        evaluation.refresh_from_db()
        self.assertEqual(evaluation.respect_consignes, Critere.OUI)
        self.assertEqual(evaluation.version, 2)
        rectification = RectificationEvaluation.objects.get(evaluation=evaluation)
        self.assertEqual(rectification.avant["respect_consignes"], "NON")
        self.assertEqual(rectification.apres["respect_consignes"], "OUI")
        self.assertIn("Respect des consignes", rectification.champs_modifies)
        self.assertTrue(JournalAudit.objects.filter(action=JournalAudit.Action.RECTIFICATION).exists())

    def test_incident_exige_une_description(self):
        self.client.force_login(self.admin)
        self.client.post(self.url, self.donnees(incident_documente="on"))
        self.assertFalse(EvaluationParticipant.objects.exists())

    def test_admin_d_un_autre_evenement_refuse(self):
        self.client.force_login(self.autre_admin)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.donnees()).status_code, 403)
        self.passe.co_organisateurs.add(self.autre_admin)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_evaluation_seulement_apres_participation_effective(self):
        self.client.force_login(self.admin)
        Participation.objects.filter(pk=self.p.pk).update(present=False)
        self.assertRedirects(self.client.get(self.url), reverse("evenements:participants", args=[self.passe.pk]))
        futur = Participation.objects.create(evenement=self.evt, utilisateur=self.curieuse, present=True)
        rep = self.client.get(reverse("detecteur:evaluation", args=[futur.pk]))
        self.assertRedirects(rep, reverse("evenements:participants", args=[self.evt.pk]))

    def test_evaluations_d_autres_organisateurs_invisibles(self):
        EvaluationParticipant.objects.create(participation=self.p, auteur=self.admin, respect_reglement="NON",
                                             commentaire="Commentaire confidentiel de Nadia")
        evt_autre = creer_hackathon(self.autre_admin, titre="Hackathon IA")
        self.client.force_login(self.medecin)
        self.client.post(reverse("evenements:inscription", args=[evt_autre.pk]))
        p_autre = Participation.objects.get(evenement=evt_autre, utilisateur=self.medecin)
        self.client.force_login(self.autre_admin)
        rep = self.client.get(reverse("detecteur:detail", args=[p_autre.pk]))
        self.assertEqual(rep.status_code, 200)
        self.assertNotContains(rep, "Commentaire confidentiel de Nadia")
        self.assertContains(rep, "Point d&#x27;attention isolé")


class HistoriqueTests(BaseDetecteurTest):
    def _evaluation(self, titre, jours, **criteres):
        evt = creer_hackathon(self.admin, titre=titre, debut=timezone.now() - timedelta(days=jours))
        p = Participation.objects.create(evenement=evt, utilisateur=self.medecin, present=True)
        evaluation = EvaluationParticipant.objects.create(participation=p, auteur=self.admin, **criteres)
        return evaluation

    def test_aucun_historique(self):
        self.assertEqual(historique.analyser(self.medecin)["etat"], historique.AUCUN)

    def test_un_avis_negatif_isole_n_est_pas_une_preuve(self):
        self._evaluation("A", 20, respect_consignes="NON")
        self.assertEqual(historique.analyser(self.medecin)["etat"], historique.ISOLE)

    def test_plusieurs_evenements_negatifs_a_examiner(self):
        self._evaluation("A", 20, respect_consignes="NON")
        self._evaluation("B", 40, incident_documente=True, incident_description="Matériel dégradé")
        resultat = historique.analyser(self.medecin)
        self.assertEqual(resultat["etat"], historique.A_EXAMINER)
        self.assertEqual(resultat["incidents"], 1)

    def test_anciennete_pondere(self):
        ancienne = self._evaluation("A", 20, respect_consignes="NON")
        EvaluationParticipant.objects.filter(pk=ancienne.pk).update(modifie_le=timezone.now() - timedelta(days=900))
        vieille = self._evaluation("B", 40, respect_reglement="NON")
        EvaluationParticipant.objects.filter(pk=vieille.pk).update(modifie_le=timezone.now() - timedelta(days=1000))
        self.assertEqual(historique.analyser(self.medecin)["etat"], historique.ISOLE)

    def test_presence_comptee_seulement_si_pointage(self):
        sans_pointage = creer_hackathon(self.admin, titre="Sans pointage", debut=timezone.now() - timedelta(days=5))
        Participation.objects.create(evenement=sans_pointage, utilisateur=self.medecin, present=False)
        resultat = historique.analyser(self.medecin)
        self.assertIsNone(resultat["taux_presence"])
        self.assertEqual(resultat["absences"], 0)
        self.assertEqual(resultat["etat"], historique.NEUTRE)


@skipUnless(os.environ.get("DETECTEUR_TEST_MODELE") == "1", "Modèle d'embeddings local requis")
class SemantiqueReelleTests(BaseDetecteurTest):
    def setUp(self):
        super().setUp()
        from evenements import semantique
        self.reglage = override_settings(EVENEMENTS_IA_ACTIVE=True)
        self.reglage.enable()
        semantique._echec_le = None
        if semantique._charger() is None:
            self.skipTest("Modèle indisponible")

    def tearDown(self):
        self.reglage.disable()

    def test_cas_du_cahier_des_charges(self):
        fiche = fiche_medicale(self.medecin)
        resultat = coherence.analyser(fiche, self.evt)
        self.assertEqual(resultat["mode"], "semantique")
        self.assertIn(resultat["etat"], [coherence.A_CLARIFIER, coherence.INSUFFISANTE])
        fiche.apprentissages = ["Cybersécurité"]
        fiche.objectifs = "Je veux apprendre à protéger les systèmes d'information des hôpitaux."
        fiche.save()
        self.assertIn(coherence.analyser(fiche, self.evt)["etat"], [coherence.ELEVEE, coherence.PERTINENTE])
        fiche.apprentissages, fiche.objectifs = [], ""
        fiche.save()
        reponse = coherence.analyser(fiche, self.evt, reponse="jveu aprendre a securiser les donné des patient")
        self.assertIn(reponse["etat"], [coherence.ELEVEE, coherence.PERTINENTE])
