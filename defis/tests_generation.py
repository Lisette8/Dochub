import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from defis import generation, ia
from defis.models import ConfigurationDefis, Defi, Question, Ressource
from defis.tests_outils import PHRASE, BaseDefis, defi_ia, question_ia, reponse_ia
from notifications.models import Notification

G = ConfigurationDefis.Generation
S = Defi.Statut


class ServiceTests(SimpleTestCase):
    def servir(self, *reponses):
        recues = []

        class Serveur(BaseHTTPRequestHandler):
            def do_POST(self):
                recues.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                statut, texte, *reste = reponses[min(len(recues), len(reponses)) - 1]
                self.send_response(statut)
                if reste:
                    self.send_header("Retry-After", reste[0])
                self.end_headers()
                self.wfile.write(json.dumps({"choices": [{"message": {"content": texte}}]}).encode())

            def log_message(self, *args):
                pass

        serveur = HTTPServer(("127.0.0.1", 0), Serveur)
        threading.Thread(target=serveur.serve_forever, daemon=True).start()
        self.addCleanup(serveur.server_close)
        self.addCleanup(serveur.shutdown)
        reglages = override_settings(
            DEFIS_IA_ACTIVE=True, DEFIS_IA_URL=f"http://127.0.0.1:{serveur.server_port}/v1", DEFIS_IA_CLE="cle-test",
            DEFIS_IA_MODELE="essai", DEFIS_ASYNCHRONE=False,
        )
        reglages.enable()
        self.addCleanup(reglages.disable)
        return recues

    def test_demande_structuree(self):
        recues = self.servir((200, '```json\n{"ok": true}\n```'))
        self.assertEqual(ia.demander("S", "M", {"type": "object"}, "essai"), {"ok": True})
        entetes, corps = recues[0]
        self.assertEqual(entetes["Authorization"], "Bearer cle-test")
        self.assertEqual(corps["response_format"]["type"], "json_schema")

    def test_reprise_apres_erreurs(self):
        recues = self.servir((400, ""), (503, ""), (200, '{"ok": 1}'))
        self.assertEqual(ia.demander("S", "M", {}, "essai"), {"ok": 1})
        self.assertNotIn("response_format", recues[1][1])

    def test_messages_d_erreur(self):
        for statut, texte, message in ((401, "", "clé"), (404, "", "introuvable"), (429, "", "quota"), (413, "", "limite"), (200, "bonjour", "illisible")):
            with self.subTest(statut=statut):
                self.servir((statut, texte))
                with self.assertRaisesMessage(ia.IAIndisponible, message):
                    ia.demander("S", "M", {}, "essai")

    def test_attente_demandee_par_le_service(self):
        self.servir((429, "", "41.5"), (200, '{"ok": 1}'))
        with override_settings(DEFIS_ASYNCHRONE=True), patch("defis.ia.time.sleep") as pause:
            self.assertEqual(ia.demander("S", "M", {}, "essai"), {"ok": 1})
        pause.assert_called_once_with(42.5)

    def test_quota_du_jour_epuise_sans_attendre(self):
        recues = self.servir((429, "", "3600"))
        with self.assertRaisesMessage(ia.IAIndisponible, "quota"):
            ia.demander("S", "M", {}, "essai")
        self.assertEqual(len(recues), 1)

    @override_settings(DEFIS_IA_JETONS=3500, DEFIS_IA_REFLEXION="low")
    def test_limites_transmises(self):
        recues = self.servir((200, '{"ok": 1}'))
        ia.demander("S", "M", {}, "essai")
        self.assertEqual((recues[0][1]["max_completion_tokens"], recues[0][1]["reasoning_effort"]), (3500, "low"))

    @override_settings(DEFIS_IA_ACTIVE=True, DEFIS_IA_URL="https://generativelanguage.googleapis.com/v1beta/openai/", DEFIS_IA_CLE="")
    def test_non_configuree_sans_cle(self):
        self.assertFalse(ia.configuree())


@patch("defis.generation.ia.configuree", return_value=True)
class GenerationTests(BaseDefis):
    def setUp(self):
        super().setUp()
        self.evt = self.evenement()
        self.connecter(self.admin)

    def generer(self, *reponses, **donnees):
        with patch("defis.generation.ia.demander", side_effect=list(reponses)) as demander, patch(
            "defis.views_gestion.ia.configuree", return_value=True,
        ), self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("defis:generer", args=[self.evt.pk]), donnees)
        self.config.refresh_from_db()
        return demander

    def test_brouillon_fonde_sur_la_ressource_et_la_description(self, configuree):
        self.config = self.activer(self.evt)
        ressource = self.ressource(self.evt, texte="La vue class-based regroupe les méthodes HTTP dans une seule classe Python réutilisable.")
        citation = "La vue class-based regroupe les méthodes HTTP"
        demander = self.generer(reponse_ia(defi_ia(questions=[question_ia(), question_ia(enonce="Que regroupe la vue ?", passage="P2", citation=citation)])))
        message = demander.call_args.args[1]
        self.assertIn(PHRASE, message)
        self.assertIn("class-based", message)
        self.assertNotIn(self.admin.email, message)
        self.assertNotIn(self.admin.last_name, message)
        defi = self.evt.defis.get()
        self.assertEqual((defi.statut, defi.confiance, defi.description_seule), (S.BROUILLON, 95, False))
        reference = defi.references.get(ressource=ressource)
        self.assertEqual((reference.source, reference.repere, reference.citation), ("Support", "Page 1", citation))
        self.assertEqual(self.config.generation, G.TERMINEE)

    def test_description_seule_signalee(self, configuree):
        self.config = self.activer(self.evt)
        self.generer(reponse_ia(defi_ia()))
        defi = self.evt.defis.get()
        self.assertTrue(defi.description_seule)
        self.assertLessEqual(defi.confiance, generation.CONFIANCE_DESCRIPTION)
        self.assertIn("description", self.config.generation_message)

    def test_ressource_desactivee_ou_en_echec_ignoree(self, configuree):
        self.config = self.activer(self.evt)
        self.ressource(self.evt, texte="SECRET-INACTIF " * 20, active=False)
        self.ressource(self.evt, texte="SECRET-ECHEC " * 20, analyse=Ressource.Analyse.ECHEC)
        self.assertNotIn("SECRET", self.generer(reponse_ia(defi_ia())).call_args.args[1])

    def test_proposition_sans_source_ecartee(self, configuree):
        self.config = self.activer(self.evt)
        fausse = reponse_ia(defi_ia(questions=[question_ia(citation="Une phrase absente de tous les documents fournis.")]))
        demander = self.generer(fausse, fausse)
        self.assertEqual(demander.call_count, 2)
        self.assertFalse(self.evt.defis.exists())
        self.assertEqual(self.config.generation, G.ECHEC)

    def test_proposition_ecartee_redemandee_une_fois(self, configuree):
        self.config = self.activer(self.evt, nombre=2)
        self.generer(reponse_ia(defi_ia("Un"), defi_ia("Un")), reponse_ia(defi_ia("Deux")))
        self.assertEqual({d.titre for d in self.evt.defis.all()}, {"Un", "Deux"})

    def test_contenu_insuffisant(self, configuree):
        self.evt.description = "Court."
        self.evt.save()
        self.config = self.activer(self.evt)
        demander = self.generer()
        self.assertFalse(demander.called)
        self.assertIn("insuffisant", self.config.generation_message)

    def test_evenement_non_adapte_puis_force(self, configuree):
        self.config = self.activer(self.evt)
        self.generer(reponse_ia(adapte=False, raison="Cérémonie sans objectif pédagogique."))
        self.assertEqual((self.config.generation, self.config.generation_message), (G.NON_ADAPTE, "Cérémonie sans objectif pédagogique."))
        self.assertFalse(self.evt.defis.exists())
        self.assertContains(self.client.get(reverse("defis:studio", args=[self.evt.pk])), "Générer quand même")
        demander = self.generer(reponse_ia(defi_ia()), force="1")
        self.assertIn("L'organisateur a décidé", demander.call_args.args[1])
        self.assertTrue(self.evt.defis.exists())

    def test_defis_desactives(self, configuree):
        self.config = self.activer(self.evt, active=False)
        self.assertFalse(self.generer().called)

    def test_panne_de_l_ia(self, configuree):
        self.config = self.activer(self.evt)
        self.generer(ia.IAIndisponible("Le service d'IA ne répond pas."))
        self.assertEqual(self.config.generation, G.ECHEC)
        self.assertEqual(self.client.get(reverse("defis:studio", args=[self.evt.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("evenements:detail", args=[self.evt.pk])).status_code, 200)

    @override_settings(DEFIS_IA_LOT=1)
    def test_panne_au_milieu_garde_les_propositions(self, configuree):
        self.config = self.activer(self.evt, nombre=2)
        self.generer(reponse_ia(defi_ia()), ia.IAIndisponible("Quota atteint."))
        self.assertEqual(self.evt.defis.count(), 1)
        self.assertIn("Quota atteint", self.config.generation_message)

    def test_tout_regenerer_garde_les_publies(self, configuree):
        self.config = self.activer(self.evt)
        publie, brouillon = self.defi(self.evt), self.defi(self.evt, titre="Ancien", statut=S.BROUILLON)
        self.generer(reponse_ia(defi_ia("Nouveau")), remplacer="1")
        self.assertTrue(Defi.objects.filter(pk=publie.pk, statut=S.PUBLIE).exists())
        self.assertFalse(Defi.objects.filter(pk=brouillon.pk).exists())
        self.assertTrue(self.evt.defis.filter(titre="Nouveau", statut=S.BROUILLON).exists())

    def test_regenerer_un_seul(self, configuree):
        self.config = self.activer(self.evt)
        premier, second = self.defi(self.evt, titre="A", type="QCM", statut=S.BROUILLON), self.defi(self.evt, titre="B", statut=S.BROUILLON)
        with patch("defis.generation.ia.demander", return_value=reponse_ia(defi_ia("Refait"))), self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("defis:defi_action", args=[premier.pk]), {"action": "regenerer"})
        premier.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((premier.titre, second.titre), ("Refait", "B"))
        self.assertEqual(premier.journal.first().action, "Régénéré par l'IA")

    def test_generation_simultanee_refusee(self, configuree):
        self.config = self.activer(self.evt)
        with patch("defis.generation.taches.lancer"):
            self.assertTrue(generation.demarrer(self.evt, self.admin))
            self.assertFalse(generation.demarrer(self.evt, self.admin))

    def test_tous_les_formats(self, configuree):
        types = {
            "QCM": question_ia(),
            "VRAI_FAUX": question_ia(type="VRAI_FAUX", affirmation_vraie=True),
            "COURTE": question_ia(type="COURTE", reponses_acceptees=["une table"], criteres=[{"libelle": "Table", "points": 1}]),
            "SCENARIO": question_ia(type="OUVERTE", criteres=[{"libelle": "Justifie", "points": 2}]),
            "ASSOCIATION": question_ia(type="CLASSEMENT", ordre=["Un", "Deux", "Trois"]),
            "REFLEXION": question_ia(type="OUVERTE", criteres=[{"libelle": "Argumente", "points": 3}]),
        }
        for type_defi, question in types.items():
            with self.subTest(type=type_defi):
                lignes = generation.passages(self.evt)
                proposition = generation.construire(defi_ia(questions=[question]), (type_defi, "FACILE"), lignes, True)
                self.assertEqual(len(proposition["questions"]), 1)
        etapes = generation.construire(
            defi_ia(questions=[question_ia(), question_ia(type="ASSOCIATION", paires=[{"gauche": "A", "droite": "1"}, {"gauche": "B", "droite": "2"}])]),
            ("ETAPES", "FACILE"), generation.passages(self.evt), True,
        )
        self.assertEqual([q.type for q in etapes["questions"]], ["QCM", "ASSOCIATION"])

    def test_identifiants_de_passage_retires(self, configuree):
        brut = defi_ia(contexte="P3", consigne="Que décrit le modèle Django ?", explication="Vu dans le cours (P1).")
        champs = generation.construire(brut, ("QCM", "FACILE"), generation.passages(self.evt), True)["champs"]
        self.assertEqual((champs["contexte"], champs["explication"]), ("", "Vu dans le cours."))
        self.assertEqual(champs["consigne"], "Répondez aux questions suivantes.")

    def test_configuration_initiale_selon_l_evenement(self, configuree):
        types = {c: generation.configuration_initiale(self.evenement(categorie=c))["types"] for c in ("FORMATION", "HACKATHON", "SOCIAL")}
        self.assertIn("COURTE", types["FORMATION"])
        self.assertIn("SCENARIO", types["HACKATHON"])
        self.assertNotEqual(types["FORMATION"], types["HACKATHON"])
        cyber = generation.configuration_initiale(self.evenement(titre="Cybersécurité", categorie="CONFERENCE"))
        self.assertEqual(cyber["types"][0], "SCENARIO")
        self.assertFalse(generation.recommandation(self.evenement(categorie="SOCIAL"))[0])

    def test_plan_progressif_et_budget(self, configuree):
        config = ConfigurationDefis(evenement=self.evt, types=["QCM", "COURTE"], nombre=3, difficulte="PROGRESSIF")
        self.assertEqual(generation.plan(config), [("QCM", "FACILE"), ("COURTE", "INTERMEDIAIRE"), ("QCM", "DIFFICILE")])
        lignes = [{"id": f"P{i}", "ressource": 1 + i % 2, "texte": "x" * 900, "source": "", "repere": ""} for i in range(1, 60)]
        with override_settings(DEFIS_IA_CARACTERES=9000):
            choisies = generation._choisir(lignes, 0, 1)
        self.assertLessEqual(sum(len(l["texte"]) for l in choisies), 9000)
        self.assertEqual({l["ressource"] for l in choisies}, {1, 2})


class PublicationTests(BaseDefis):
    def setUp(self):
        super().setUp()
        self.evt = self.evenement()
        self.config = self.activer(self.evt)
        self.inscrire(self.evt, self.alice)
        self.brouillon = self.defi(self.evt, statut=S.BROUILLON, publie_le=None)
        self.connecter(self.admin)

    def action(self, defi, action):
        return self.client.post(reverse("defis:defi_action", args=[defi.pk]), {"action": action})

    def publier(self, *defis):
        return self.client.post(reverse("defis:publier", args=[self.evt.pk]), {"defi": [d.pk for d in defis]})

    def test_publier_la_selection(self):
        autre = self.defi(self.evt, titre="Autre", statut=S.BROUILLON)
        self.publier(self.brouillon)
        self.brouillon.refresh_from_db()
        autre.refresh_from_db()
        self.assertEqual((self.brouillon.statut, autre.statut), (S.PUBLIE, S.BROUILLON))
        self.assertIsNotNone(self.brouillon.publie_le)
        self.assertEqual(self.brouillon.journal.first().auteur, self.admin)
        self.assertTrue(Notification.objects.filter(utilisateur=self.alice, titre__contains="Nouveau défi").exists())

    def test_publication_bloquee_si_defis_desactives(self):
        ConfigurationDefis.objects.update(active=False)
        self.publier(self.brouillon)
        self.brouillon.refresh_from_db()
        self.assertEqual(self.brouillon.statut, S.BROUILLON)

    def test_defi_d_un_autre_evenement_non_publie(self):
        etranger = self.defi(self.evenement(cree_par=self.autre_admin), statut=S.BROUILLON)
        self.publier(etranger)
        etranger.refresh_from_db()
        self.assertEqual(etranger.statut, S.BROUILLON)

    def test_nouvelle_version_garde_l_historique(self):
        self.publier(self.brouillon)
        tentative = self.brouillon.tentatives.create(utilisateur=self.alice, statut="CORRIGEE", points=2, points_max=2)
        self.action(self.brouillon, "version")
        version = Defi.objects.get(famille=self.brouillon.famille, version=2)
        self.brouillon.refresh_from_db()
        self.assertEqual((version.statut, self.brouillon.statut), (S.BROUILLON, S.PUBLIE))
        self.publier(version)
        self.brouillon.refresh_from_db()
        self.assertEqual(self.brouillon.statut, S.ARCHIVE)
        self.assertTrue(self.brouillon.tentatives.filter(pk=tentative.pk).exists())

    def test_cycle_des_statuts(self):
        self.action(self.brouillon, "refuser")
        self.action(self.brouillon, "reprendre")
        self.publier(self.brouillon)
        self.action(self.brouillon, "supprimer")
        self.assertTrue(Defi.objects.filter(pk=self.brouillon.pk, statut=S.PUBLIE).exists())
        self.action(self.brouillon, "desactiver")
        self.brouillon.refresh_from_db()
        self.assertEqual(self.brouillon.statut, S.DESACTIVE)
        self.action(self.brouillon, "dupliquer")
        self.assertEqual(Defi.objects.filter(statut=S.BROUILLON).exclude(famille=self.brouillon.famille).count(), 1)

    def test_modifier_tous_les_types(self):
        defi = self.defi(self.evt, ("QCM", "VRAI_FAUX", "ASSOCIATION", "CLASSEMENT", "COURTE", "OUVERTE"), statut=S.BROUILLON)
        url = reverse("defis:defi_modifier", args=[defi.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        q = {x.type: x for x in defi.questions.all()}
        donnees = {"titre": "Nouveau titre", "consigne": "Lisez.", "contexte": "", "difficulte": "DIFFICILE", "langue": "fr", "duree": 15,
                   "tentatives_max": 2, "moment": "APRES", "explication": ""}
        for x in q.values():
            donnees |= {f"q{x.pk}-enonce": f"Modifié {x.ordre}", f"q{x.pk}-points": "4", f"q{x.pk}-notion": "n", f"q{x.pk}-explication": "e"}
        donnees |= {
            f"q{q['QCM'].pk}-choix": ["Un", "Deux", ""], f"q{q['QCM'].pk}-correct": ["1"], f"q{q['VRAI_FAUX'].pk}-vrai": "faux",
            f"q{q['ASSOCIATION'].pk}-gauche": ["A", "B"], f"q{q['ASSOCIATION'].pk}-droite": ["1", "2"],
            f"q{q['CLASSEMENT'].pk}-element": ["X", "Y", "Z"], f"q{q['COURTE'].pk}-acceptees": "oui\nouais",
            f"q{q['COURTE'].pk}-critere": ["Dit oui"], f"q{q['COURTE'].pk}-critere-points": ["3"],
            f"q{q['OUVERTE'].pk}-critere": ["Argument", ""], f"q{q['OUVERTE'].pk}-critere-points": ["5", ""],
        }
        rep = self.client.post(url, donnees)
        self.assertRedirects(rep, reverse("defis:defi_apercu", args=[defi.pk]))
        defi.refresh_from_db()
        self.assertEqual((defi.titre, defi.difficulte), ("Nouveau titre", "DIFFICILE"))
        qcm = Question.objects.get(pk=q["QCM"].pk)
        self.assertEqual([c["texte"] for c in qcm.options["choix"] if c["id"] in qcm.solution["bonnes"]], ["Deux"])
        self.assertEqual(Question.objects.get(pk=q["VRAI_FAUX"].pk).solution, {"vrai": False})
        self.assertEqual(Question.objects.get(pk=q["COURTE"].pk).solution["acceptees"], ["oui", "ouais"])
        self.assertEqual(Question.objects.get(pk=q["OUVERTE"].pk).points, 5)
        self.assertEqual(defi.bareme, 4 * 4 + 3 + 5)

    def test_modification_invalide_ou_publiee(self):
        url, pk = reverse("defis:defi_modifier", args=[self.brouillon.pk]), self.brouillon.questions.get().pk
        rep = self.client.post(url, {"titre": "T", f"q{pk}-enonce": "Assez long", f"q{pk}-choix": ["Un", "Deux"]})
        self.assertContains(rep, "au moins une bonne", status_code=400)
        self.publier(self.brouillon)
        self.assertEqual(self.client.post(url, {"titre": "T"}).status_code, 403)

    def test_configuration_enregistree(self):
        url = reverse("defis:configurer", args=[self.evt.pk])
        donnees = {"active": "on", "nombre": 4, "types": ["QCM", "COURTE"], "difficulte": "PROGRESSIF", "langue": "en", "duree": 12,
                   "public_cible": "Étudiants", "objectifs": "", "moment": "TOUJOURS", "tentatives_max": 2, "classement": "on",
                   "classement_visibilite": "PUBLIC"}
        self.client.post(url, donnees)
        self.config.refresh_from_db()
        self.assertEqual((self.config.types, self.config.langue, self.config.classement), (["QCM", "COURTE"], "en", True))
        self.assertEqual(self.client.post(url, {**donnees, "types": []}).status_code, 400)
