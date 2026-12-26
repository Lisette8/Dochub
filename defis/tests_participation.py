import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from defis import correction, ia, participation, statistiques
from defis.models import ConfigurationDefis, Defi, ProfilDefis, Reponse, Tentative
from defis.tests_outils import BaseDefis
from evenements.models import Evenement, Participation
from notifications.models import Notification

S = Defi.Statut
T = Tentative.Statut


class BaseParticipation(BaseDefis):
    def setUp(self):
        super().setUp()
        self.evt = self.evenement()
        self.config = self.activer(self.evt)
        self.inscrire(self.evt, self.alice)
        self.connecter(self.alice)

    def commencer(self, defi):
        self.client.post(reverse("defis:commencer", args=[defi.pk]))
        return Tentative.objects.filter(defi=defi).first()

    def reponses(self, tentative, **par_type):
        donnees = {}
        for r in tentative.reponses.select_related("question"):
            valeur = par_type.get(r.question.type)
            if isinstance(valeur, dict):
                donnees |= {f"q{r.question_id}-{k}": v for k, v in valeur.items()}
            elif valeur is not None:
                donnees[f"q{r.question_id}"] = valeur
        return donnees

    def soumettre(self, tentative, **par_type):
        with self.captureOnCommitCallbacks(execute=True):
            rep = self.client.post(reverse("defis:soumettre", args=[tentative.pk]), self.reponses(tentative, **par_type))
        tentative.refresh_from_db()
        return rep


class AccesTests(BaseParticipation):
    def test_seuls_les_publies_sont_visibles(self):
        self.defi(self.evt, titre="Visible")
        for statut in (S.BROUILLON, S.DESACTIVE, S.REFUSE, S.ARCHIVE):
            cache = self.defi(self.evt, titre=f"CACHE-{statut}", statut=statut)
            self.assertEqual(self.client.post(reverse("defis:commencer", args=[cache.pk])).status_code, 404)
        for nom, args in (("evenement", [self.evt.pk]), ("mes_defis", [])):
            rep = self.client.get(reverse(f"defis:{nom}", args=args))
            self.assertContains(rep, "Visible")
            self.assertNotContains(rep, "CACHE-")
        self.assertNotContains(self.client.get(reverse("evenements:detail", args=[self.evt.pk])), "CACHE-")

    def test_non_inscrit_attente_ou_admin(self):
        defi = self.defi(self.evt)
        Participation.objects.create(evenement=self.evt, utilisateur=self.bob, statut=Participation.Statut.LISTE_ATTENTE)
        for utilisateur in (self.bob, self.admin):
            self.connecter(utilisateur)
            self.assertEqual(self.client.post(reverse("defis:commencer", args=[defi.pk])).status_code, 404)
            self.assertEqual(self.client.get(reverse("defis:evenement", args=[self.evt.pk])).status_code, 404)

    def test_defis_desactives_ou_evenement_annule(self):
        defi = self.defi(self.evt)
        ConfigurationDefis.objects.update(active=False)
        self.assertEqual(self.client.post(reverse("defis:commencer", args=[defi.pk])).status_code, 404)
        ConfigurationDefis.objects.update(active=True)
        Evenement.objects.filter(pk=self.evt.pk).update(statut=Evenement.Statut.ANNULE)
        self.assertEqual(self.client.get(reverse("defis:evenement", args=[self.evt.pk])).status_code, 404)

    def test_corrige_absent_avant_la_soumission(self):
        defi = self.defi(self.evt, ("QCM", "VRAI_FAUX", "ASSOCIATION", "CLASSEMENT", "COURTE", "OUVERTE"), explication="CORRIGE-GLOBAL")
        tentative = self.commencer(defi)
        for url in (reverse("defis:repondre", args=[tentative.pk]), reverse("defis:evenement", args=[self.evt.pk])):
            contenu = self.client.get(url).content.decode()
            for secret in ("CORRIGE-", "bonnes", "acceptees", "La migration", "Rôle du modèle", "solution"):
                self.assertNotIn(secret, contenu)
        rep = self.client.post(reverse("defis:enregistrer", args=[tentative.pk]), self.reponses(tentative, QCM="a"))
        self.assertEqual(json.loads(rep.content), {"ok": True})
        self.assertRedirects(self.client.get(reverse("defis:resultat", args=[tentative.pk])), reverse("defis:repondre", args=[tentative.pk]))

    def test_tentative_d_un_autre_participant(self):
        self.inscrire(self.evt, self.bob)
        tentative = self.commencer(self.defi(self.evt))
        self.connecter(self.bob)
        for methode, nom in (("get", "repondre"), ("get", "resultat"), ("post", "enregistrer"), ("post", "soumettre")):
            self.assertEqual(getattr(self.client, methode)(reverse(f"defis:{nom}", args=[tentative.pk])).status_code, 404)
        self.assertTrue(Tentative.objects.get(pk=tentative.pk).est_en_cours)

    def test_moments(self):
        maintenant = timezone.now()
        for debut, moment, attendu in (
            (5, "APRES", "attente"), (-1, "APRES", "attente"), (-5, "APRES", "ouvert"), (5, "PENDANT", "attente"), (-1, "PENDANT", "ouvert"),
            (-5, "PENDANT", "ferme"), (-1, "TOUJOURS", "ouvert"), (-5, "TOUJOURS", "ouvert"), (5, "TOUJOURS", "attente"),
        ):
            with self.subTest(debut=debut, moment=moment):
                evt = self.evenement(date_evenement=maintenant + timedelta(hours=debut))
                self.assertEqual(participation.disponibilite(Defi(evenement=evt, moment=moment))[0], attendu)

    def test_moment_verifie_par_le_serveur(self):
        evt = self.evenement(date_evenement=timezone.now() + timedelta(days=1))
        self.activer(evt)
        self.inscrire(evt, self.alice)
        self.assertIsNone(self.commencer(self.defi(evt)))


class DeroulementTests(BaseParticipation):
    def test_correction_automatique(self):
        defi = self.defi(self.evt, ("QCM", "VRAI_FAUX", "ASSOCIATION", "CLASSEMENT", "COURTE"))
        tentative = self.commencer(defi)
        self.soumettre(tentative, QCM="a", VRAI_FAUX="vrai", ASSOCIATION={"g1": "d1", "g2": "d1"},
                       CLASSEMENT={"e2": "1", "e1": "2", "e3": "3"}, COURTE="  la Migration ")
        self.assertEqual((tentative.statut, tentative.points), (T.CORRIGEE, Decimal("9.00")))
        self.assertEqual(tentative.points_max, 10)
        rep = self.client.get(reverse("defis:resultat", args=[tentative.pk]))
        self.assertContains(rep, "CORRIGE-1")
        self.assertContains(rep, "Notion à revoir : notion 3")

    def test_qcm_a_plusieurs_reponses(self):
        defi = self.defi(self.evt)
        question = defi.questions.get()
        question.solution, question.options = {"bonnes": ["a", "b"]}, {**question.options, "multiple": True}
        for choix, part in ((["a", "b"], 1), (["a"], 0.5), (["a", "c"], 0), (["a", "b", "c"], 0.5), (["c"], 0)):
            with self.subTest(choix=choix):
                self.assertEqual(correction.part_correcte(question, {"choix": choix}), part)

    def test_reponses_fabriquees_ignorees(self):
        defi = self.defi(self.evt, ("QCM", "ASSOCIATION", "CLASSEMENT"))
        tentative = self.commencer(defi)
        self.soumettre(tentative, QCM=["b", "a"], ASSOCIATION={"g1": "zz"}, CLASSEMENT={"e1": "1", "e2": "1", "e3": "1"})
        contenus = [r.contenu for r in tentative.reponses.all()]
        self.assertEqual(contenus, [{"choix": ["a"]}, {"paires": {}}, {"ordre": []}])

    def test_reprise_apres_actualisation(self):
        tentative = self.commencer(self.defi(self.evt, ("COURTE",)))
        self.client.post(reverse("defis:enregistrer", args=[tentative.pk]), self.reponses(tentative, COURTE="ma réponse"))
        self.assertContains(self.client.get(reverse("defis:repondre", args=[tentative.pk])), "ma réponse")
        self.assertEqual(self.commencer(tentative.defi), tentative)
        self.assertEqual(Tentative.objects.count(), 1)

    def test_nombre_de_tentatives(self):
        defi = self.defi(self.evt, tentatives_max=2)
        premiere = self.commencer(defi)
        self.soumettre(premiere, QCM="b")
        rep = self.client.get(reverse("defis:resultat", args=[premiere.pk]))
        self.assertNotContains(rep, "CORRIGE-1")
        self.assertNotContains(rep, "Réponse attendue")
        seconde = self.commencer(defi)
        self.assertEqual(seconde.numero, 2)
        self.soumettre(seconde, QCM="a")
        self.commencer(defi)
        self.assertEqual(Tentative.objects.count(), 2)
        self.assertContains(self.client.get(reverse("defis:resultat", args=[premiere.pk])), "CORRIGE-1")

    def test_double_soumission(self):
        tentative = self.commencer(self.defi(self.evt))
        self.soumettre(tentative, QCM="b")
        self.soumettre(tentative, QCM="a")
        self.assertEqual(tentative.points, 0)
        rep = self.client.post(reverse("defis:enregistrer", args=[tentative.pk]), self.reponses(tentative, QCM="a"))
        self.assertEqual(rep.status_code, 409)

    def test_temps_controle_par_le_serveur(self):
        tentative = self.commencer(self.defi(self.evt, duree=5, duree_limitee=True))
        self.assertAlmostEqual((tentative.limite_le - tentative.commencee_le).total_seconds(), 300, delta=1)
        self.client.post(reverse("defis:enregistrer", args=[tentative.pk]), self.reponses(tentative, QCM="a"))
        Tentative.objects.filter(pk=tentative.pk).update(
            commencee_le=timezone.now() - timedelta(minutes=10), limite_le=timezone.now() - timedelta(minutes=5),
        )
        rep = self.client.post(reverse("defis:enregistrer", args=[tentative.pk]), self.reponses(tentative, QCM="b"))
        self.assertEqual(rep.status_code, 409)
        self.soumettre(tentative, QCM="b")
        self.assertEqual((tentative.statut, tentative.points), (T.CORRIGEE, 2))
        self.assertEqual(tentative.soumise_le, tentative.limite_le)

    def test_abandon_cloture_a_l_expiration(self):
        tentative = self.commencer(self.defi(self.evt, duree_limitee=True))
        Tentative.objects.filter(pk=tentative.pk).update(limite_le=timezone.now() - timedelta(minutes=5))
        with self.captureOnCommitCallbacks(execute=True):
            self.client.get(reverse("defis:evenement", args=[self.evt.pk]))
        tentative.refresh_from_db()
        self.assertEqual((tentative.statut, tentative.points), (T.CORRIGEE, 0))

    def test_fin_de_l_evenement_limite_un_defi_pendant(self):
        self.evt.date_evenement, self.evt.date_fin = timezone.now() - timedelta(minutes=50), timezone.now() + timedelta(minutes=10)
        self.evt.save()
        self.assertEqual(self.commencer(self.defi(self.evt, moment="PENDANT")).limite_le, self.evt.date_fin)


@override_settings(DEFIS_IA_CORRECTION=True, DEFIS_SEUIL_CONFIANCE=70)
@patch("defis.correction.ia.configuree", return_value=True)
class CorrectionAssisteeTests(BaseParticipation):
    def evaluation(self, confiance=0.9, points=(2, 0.5)):
        return {"evaluations": [{
            "question": 1, "confiance": confiance, "retour": "Bon rôle, exemple à préciser.",
            "criteres": [{"numero": i, "points": p, "justification": "Lu dans la réponse"} for i, p in enumerate(points, start=1)],
        }]}

    def passer(self, resultat, texte="Le modèle décrit une table."):
        tentative = self.commencer(self.defi(self.evt, ("OUVERTE",)))
        with patch("defis.correction.ia.demander", side_effect=[resultat]) as demander:
            self.soumettre(tentative, OUVERTE=texte)
        return tentative, demander

    def test_confiance_suffisante(self, configuree):
        tentative, demander = self.passer(self.evaluation())
        self.assertEqual((tentative.statut, tentative.points), (T.CORRIGEE, Decimal("2.50")))
        message = demander.call_args.args[1]
        self.assertNotIn(self.alice.email, message)
        self.assertNotIn(self.alice.last_name, message)
        rep = self.client.get(reverse("defis:resultat", args=[tentative.pk]))
        self.assertContains(rep, "exemple à préciser")
        self.assertContains(rep, "assistée par l&#x27;IA" if b"&#x27;IA" in rep.content else "assistée par l'IA")

    def test_confiance_faible_verifiee_par_un_organisateur(self, configuree):
        tentative, _ = self.passer(self.evaluation(confiance=0.4))
        self.assertEqual(tentative.statut, T.A_VERIFIER)
        self.assertNotContains(self.client.get(reverse("defis:resultat", args=[tentative.pk])), "exemple à préciser")
        self.assertTrue(Notification.objects.filter(utilisateur=self.admin, titre__contains="à vérifier").exists())
        reponse = tentative.reponses.get()
        url = reverse("defis:reponse_valider", args=[reponse.pk])
        self.assertEqual(self.client.post(url, {"points": 3}).status_code, 403)
        self.connecter(self.autre_admin)
        self.assertEqual(self.client.post(url, {"points": 3}).status_code, 403)
        self.connecter(self.admin)
        self.assertContains(self.client.get(reverse("defis:verifications", args=[self.evt.pk])), "Lu dans la réponse")
        self.client.post(url, {"points": 9})
        tentative.refresh_from_db()
        self.assertEqual(tentative.statut, T.A_VERIFIER)
        self.client.post(url, {"points": "2.75", "retour": "Très bien."})
        tentative.refresh_from_db()
        self.assertEqual((tentative.statut, tentative.points), (T.CORRIGEE, Decimal("2.75")))
        self.assertTrue(Notification.objects.filter(utilisateur=self.alice, titre__contains="est corrigé").exists())

    def test_ia_en_panne_ou_incomplete(self, configuree):
        for resultat in (ia.IAIndisponible("x"), {"evaluations": []}, self.evaluation(points=(2,)), {"evaluations": "?"}):
            with self.subTest(resultat=str(resultat)):
                Tentative.objects.all().delete()
                self.assertEqual(self.passer(resultat)[0].statut, T.A_VERIFIER)

    def test_note_bornee(self, configuree):
        self.assertEqual(self.passer(self.evaluation(points=(50, -4)))[0].points, 2)

    def test_reponse_vide_sans_ia(self, configuree):
        tentative, demander = self.passer(self.evaluation(), texte="  ")
        self.assertFalse(demander.called)
        self.assertEqual((tentative.statut, tentative.points), (T.CORRIGEE, 0))

    def test_correction_interrompue(self, configuree):
        tentative = self.commencer(self.defi(self.evt, ("OUVERTE",)))
        self.client.post(reverse("defis:soumettre", args=[tentative.pk]), self.reponses(tentative, OUVERTE="Texte"))
        Tentative.objects.filter(pk=tentative.pk).update(soumise_le=timezone.now() - timedelta(hours=1))
        self.connecter(self.admin)
        self.assertContains(self.client.get(reverse("defis:verifications", args=[self.evt.pk])), "Texte")


class SuiviTests(BaseParticipation):
    def tentative(self, utilisateur, defi, points, **kwargs):
        maintenant = timezone.now()
        t = Tentative.objects.create(**{
            "defi": defi, "utilisateur": utilisateur, "statut": T.CORRIGEE, "points": points, "points_max": 2,
            "commencee_le": maintenant - timedelta(seconds=90), "soumise_le": maintenant, "corrigee_le": maintenant, **kwargs,
        })
        Reponse.objects.create(tentative=t, question=defi.questions.get(), statut="CORRIGEE", points=points)
        return t

    def test_adaptation_selon_les_resultats(self):
        ConfigurationDefis.objects.update(adaptation=True)
        niveaux = {d: self.defi(self.evt, titre=d, difficulte=d) for d in ("FACILE", "INTERMEDIAIRE", "DIFFICILE")}
        self.assertEqual(self.premier(), ("FACILE", "Conseillé pour commencer"))
        for i in range(2):
            self.tentative(self.alice, self.defi(self.evt, titre=f"fait {i}"), 2)
        self.assertEqual(self.premier()[0], "INTERMEDIAIRE")
        self.assertIn("100 %", self.premier()[1])
        self.tentative(self.alice, niveaux["INTERMEDIAIRE"], 0)
        self.assertEqual(self.premier()[0], "FACILE")
        self.assertIn("notion 1", self.premier()[1])
        self.assertEqual(len(participation.liste(self.evt, self.alice)), 5)

    def premier(self):
        ligne = participation.liste(self.evt, self.alice)[0]
        return ligne["defi"].titre, ligne["conseil"]

    def test_sans_adaptation_meme_parcours(self):
        self.inscrire(self.evt, self.bob)
        defis = [self.defi(self.evt, titre=str(i), difficulte=d) for i, d in enumerate(("DIFFICILE", "FACILE", "INTERMEDIAIRE"))]
        self.tentative(self.alice, defis[1], 0)
        for utilisateur in (self.alice, self.bob):
            lignes = participation.liste(self.evt, utilisateur)
            self.assertEqual([l["defi"].titre for l in lignes], ["0", "1", "2"])
            self.assertFalse(any(l["conseil"] for l in lignes))

    def test_classement_facultatif_et_visibilite(self):
        self.tentative(self.alice, self.defi(self.evt), 2)
        url = reverse("defis:classement", args=[self.evt.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        for visibilite, alice, bob in (("PUBLIC", 200, 200), ("PARTICIPANTS", 200, 404), ("GESTION", 404, 404)):
            ConfigurationDefis.objects.update(classement=True, classement_visibilite=visibilite)
            for utilisateur, statut in ((self.alice, alice), (self.bob, bob), (self.admin, 200)):
                with self.subTest(visibilite=visibilite, utilisateur=utilisateur.email):
                    self.connecter(utilisateur)
                    rep = self.client.get(url)
                    self.assertEqual(rep.status_code, statut)
                    if statut == 200 and utilisateur != self.alice:
                        self.assertNotContains(rep, self.alice.last_name)
                        self.assertContains(rep, "Participant 1")

    def test_classement_meilleure_tentative_et_versions(self):
        defi = self.defi(self.evt, tentatives_max=2)
        self.tentative(self.alice, defi, 1)
        self.tentative(self.alice, defi, 2, numero=2)
        self.tentative(self.alice, self.defi(self.evt, famille=defi.famille, version=2), 1)
        self.tentative(self.bob, defi, 1)
        lignes = statistiques.classement(self.evt)
        self.assertEqual([(l["utilisateur_id"], l["points"], l["termines"], l["rang"]) for l in lignes],
                         [(self.alice.pk, 2, 1, 1), (self.bob.pk, 1, 1, 2)])

    def test_pseudonyme(self):
        url = reverse("defis:pseudonyme", args=[self.evt.pk])
        self.inscrire(self.evt, self.bob)
        self.client.post(url, {"pseudonyme": "Hibou"})
        self.connecter(self.bob)
        self.client.post(url, {"pseudonyme": "hibou"})
        self.assertEqual(list(ProfilDefis.objects.values_list("pseudonyme", flat=True)), ["Hibou"])

    def test_statistiques(self):
        self.inscrire(self.evt, self.bob)
        defi = self.defi(self.evt)
        self.tentative(self.alice, defi, 2)
        self.tentative(self.bob, defi, 0)
        Tentative.objects.create(defi=self.defi(self.evt), utilisateur=self.bob)
        stats = statistiques.statistiques(self.evt)
        self.assertEqual((stats["commences"], stats["soumissions"], stats["completion"], stats["score_moyen"]), (2, 2, 67, 50))
        self.assertEqual([d["nombre"] for d in stats["distribution"]], [1, 0, 0, 0, 1])
        self.assertEqual(stats["difficiles"][0]["reussite"], 50)
        self.connecter(self.admin)
        self.assertContains(self.client.get(reverse("defis:resultats", args=[self.evt.pk])), "Énoncé 1")

    def test_ordre_du_tableau_de_bord(self):
        contenu = self.client.get(reverse("users:dashboard")).content.decode()
        self.assertLess(contenu.index("Mon compte"), contenu.index("Pour vous"))
        self.assertNotIn("Administration</h2>", contenu)
        self.connecter(self.admin)
        contenu = self.client.get(reverse("users:dashboard")).content.decode()
        self.assertLess(contenu.index("Comptes actifs"), contenu.index("Mon compte</h2>"))
        self.assertNotIn("Pour vous", contenu)
