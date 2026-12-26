import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from defis import extraction, ressources, web
from defis.models import ConfigurationDefis, Defi, Ressource
from defis.tests_outils import TEXTE, BaseDefis, docx, fichier, pdf, pptx
from evenements.models import Evenement

A = Ressource.Analyse
PAGE = {"url": "https://exemple.org/cours", "type": "text/html", "entete": "text/html; charset=utf-8"}


def page(html):
    return {**PAGE, "contenu": html.encode()}


class ExtractionTests(SimpleTestCase):
    def test_formats_lus_avec_reperes(self):
        for contenu, extension, repere in (
            (pdf(), "pdf", "Page 1"), (docx(), "docx", "Section 1"), (pptx(), "pptx", "Diapositive 1"),
            (TEXTE.encode(), "txt", "Lignes 1 à 1"),
        ):
            with self.subTest(extension=extension):
                resultat = extraction.lire_document(contenu, extension)
                self.assertEqual(resultat.extraits[0][0], repere)
                self.assertIn("Django", resultat.extraits[0][1])
                self.assertFalse(resultat.partiel)

    def test_documents_endommages(self):
        for extension in ("pdf", "docx", "pptx"):
            with self.subTest(extension=extension), self.assertRaises(extraction.Illisible):
                extraction.lire_document(b"%PDF-1.4 rien", extension)

    @patch("defis.extraction._ocr", return_value="Texte reconnu sur la page numérisée du support.")
    def test_pdf_numerise_lu_par_ocr(self, ocr):
        resultat = extraction.lire_document(pdf(""), "pdf")
        self.assertIn("reconnu", resultat.extraits[0][1])
        self.assertTrue(ocr.called)

    @patch("defis.extraction.shutil.which", return_value=None)
    def test_ancien_format_sans_lecteur(self, which):
        with self.assertRaisesMessage(extraction.Illisible, "DOCX"):
            extraction.lire_document(ressources.OLE, "doc")

    def test_types_de_liens(self):
        for url, attendu in (
            ("https://www.youtube.com/watch?v=x", "VIDEO"), ("https://youtu.be/x", "VIDEO"),
            ("https://www.canva.com/design/x/view", "PRESENTATION"), ("https://github.com/django/django", "APPLICATION"),
            ("https://docs.python.org/3/", "DOCUMENTATION"), ("https://exemple.org/", "SITE"),
            ("https://youtube.com.pirate.org/", "SITE"),
        ):
            with self.subTest(url=url):
                self.assertEqual(extraction.type_du_lien(url), attendu)

    @patch("defis.web.telecharger")
    def test_youtube_limite_aux_metadonnees(self, telecharger):
        telecharger.return_value = {**PAGE, "contenu": json.dumps({"title": "Django en bref", "author_name": "École"}).encode()}
        resultat = extraction.lire_lien("https://youtu.be/abc", "VIDEO")
        self.assertTrue(resultat.partiel)
        self.assertIn("Vidéo non analysée", resultat.message)
        self.assertEqual(resultat.titre, "Django en bref")

    @patch("defis.web.telecharger", return_value=page(
        f"<title>Cours</title><nav>MENU</nav><main><h1>Modèles</h1><p>{TEXTE}</p><p>{TEXTE}</p><script>x()</script></main>"
    ))
    def test_page_web(self, telecharger):
        resultat = extraction.lire_lien("https://exemple.org/cours", "SITE")
        texte = " ".join(t for _, t in resultat.extraits)
        self.assertIn("Django", texte)
        self.assertNotIn("MENU", texte)
        self.assertNotIn("x()", texte)
        self.assertFalse(resultat.partiel)

    @patch("defis.web.telecharger")
    def test_canva(self, telecharger):
        telecharger.return_value = page("<title>Canva</title><meta property='og:description' content='Une présentation'>")
        resultat = extraction.lire_lien("https://www.canva.com/design/x/view", "PRESENTATION")
        self.assertTrue(resultat.partiel)
        self.assertIn("export PDF", resultat.message)


class ReseauTests(SimpleTestCase):
    def test_adresses_refusees(self):
        for url in (
            "http://127.0.0.1/", "http://localhost/", "http://10.0.0.4/", "http://192.168.1.1/", "http://169.254.169.254/latest/",
            "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://db/", "http://serveur.local/", "ftp://exemple.org/",
            "file:///etc/passwd", "javascript:alert(1)", "http://exemple.org:8080/", "http://a:b@exemple.org/", "http://0.0.0.0/",
            "http://100.64.0.1/",
        ):
            with self.subTest(url=url), self.assertRaises(web.AdresseInterdite):
                web.verifier_url(url)

    @patch("defis.web.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 80)), (2, 1, 6, "", ("127.0.0.1", 80))])
    def test_domaine_qui_mene_a_une_adresse_privee(self, resolution):
        with self.assertRaises(web.AdresseInterdite):
            web.resoudre("exemple.org", 80)

    @patch("defis.web.resoudre", return_value="93.184.216.34")
    def test_redirection_vers_une_adresse_privee(self, resoudre):
        with patch("defis.web._requete", side_effect=lambda url, fin: (
            web.verifier_url(url), (302, "http://169.254.169.254/", "", "", b"")
        )[1]), self.assertRaises(web.AdresseInterdite):
            web.telecharger("https://exemple.org/", robots=False)

    def test_reponses_refusees(self):
        for statut, type_mime, message in (
            (403, "text/html", "Page privée"), (404, "text/html", "introuvable"), (200, "application/zip", "pas été téléchargé"),
        ):
            with self.subTest(statut=statut), patch("defis.web._requete", return_value=(statut, None, type_mime, type_mime, b"")):
                with self.assertRaisesMessage(web.AccesRefuse, message):
                    web.telecharger("https://exemple.org/", robots=False)

    def test_boucle_de_redirections(self):
        with patch("defis.web._requete", return_value=(302, "/suite", "", "", b"")) as requete:
            with self.assertRaisesMessage(web.AccesRefuse, "Trop de redirections"):
                web.telecharger("https://exemple.org/", robots=False)
        self.assertEqual(requete.call_count, web.REDIRECTIONS_MAX + 1)

    def test_robots_respecte(self):
        def requete(url, fin):
            return 200, None, "text/plain", "text/plain", b"User-agent: *\nDisallow: /prive"

        with patch("defis.web._requete", side_effect=requete), self.assertRaisesMessage(web.AccesRefuse, "lecture automatique"):
            web.telecharger("https://exemple.org/prive/page")

    def test_taille_limitee(self):
        class Flux:
            def read1(self, taille):
                return b"x" * taille

        with self.assertRaisesMessage(web.AccesRefuse, "trop volumineuse"):
            web._lire(Flux(), 100_000, float("inf"))


class AjoutTests(BaseDefis):
    def setUp(self):
        super().setUp()
        self.evt = self.evenement()
        self.url = reverse("defis:ressources", args=[self.evt.pk])
        self.connecter(self.admin)

    def poster(self, **donnees):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, donnees)

    def test_ajout_autonome_de_plusieurs_fichiers(self):
        rep = self.poster(
            ressource_fichier=[fichier("cours.pdf", pdf()), fichier("plan.docx", docx()), fichier("diapos.pptx", pptx())],
            ressource_fichier_titre=["Mon cours", "", ""], ressource_fichier_description=["Semaine 1", "", ""],
        )
        self.assertRedirects(rep, self.url)
        cours, plan, diapos = self.evt.ressources.all()
        self.assertEqual((cours.titre, cours.description, cours.ajoutee_par), ("Mon cours", "Semaine 1", self.admin))
        self.assertEqual(plan.titre, "plan")
        self.assertEqual(diapos.type, Ressource.Type.PRESENTATION)
        self.assertEqual({r.analyse for r in (cours, plan, diapos)}, {A.TERMINEE})
        self.assertIn("Django", cours.extraits.first().texte)
        self.assertTrue(cours.fichier.path.startswith(str(settings.DEFIS_STOCKAGE)))
        self.assertNotIn("cours", Path(cours.fichier.name).name)

    def test_fichiers_refuses(self):
        for nom, contenu, message in (
            ("virus.exe", b"MZ", "format refusé"), ("faux.pdf", b"MZ\x00\x00", "ne correspond pas"), ("vide.txt", b"", "est vide"),
            ("macro.docx", docx(**{"word/vbaProject.bin": "x"}), "ne correspond pas"), ("binaire.txt", b"\x7fELF\x00", "ne correspond pas"),
            ("faux.pptx", docx(), "ne correspond pas"),
        ):
            with self.subTest(nom=nom):
                rep = self.poster(ressource_fichier=[fichier(nom, contenu)])
                self.assertContains(rep, message, status_code=400)
        self.assertFalse(self.evt.ressources.exists())

    @override_settings(DEFIS_TAILLE_MAX_MO=0)
    def test_fichier_trop_lourd(self):
        self.assertContains(self.poster(ressource_fichier=[fichier("cours.txt", b"abc")]), "dépasse 0 Mo", status_code=400)

    @override_settings(DEFIS_ANTIVIRUS="clamscan")
    @patch("defis.ressources.shutil.which", return_value="/usr/bin/clamscan")
    def test_antivirus(self, which):
        with patch("defis.ressources.subprocess.run") as run:
            run.return_value.returncode = 1
            rep = self.poster(ressource_fichier=[fichier("cours.txt", TEXTE.encode())])
        self.assertContains(rep, "refusé par l&#x27;antivirus", status_code=400)

    def test_nom_de_fichier_nettoye(self):
        self.assertEqual(ressources._nom_propre("../../etc/pass<wd>.txt"), "passwd.txt")

    @patch("defis.web.telecharger", return_value=page(f"<title>Cours en ligne</title><p>{TEXTE}</p><p>{TEXTE}</p>"))
    def test_lien_analyse(self, telecharger):
        self.poster(ressource_lien=["https://exemple.org/cours"], ressource_lien_type=[""], ressource_lien_titre=[""],
                    ressource_lien_description=["Lecture"])
        ressource = self.evt.ressources.get()
        self.assertEqual((ressource.titre, ressource.type, ressource.analyse), ("Cours en ligne", Ressource.Type.SITE, A.TERMINEE))

    @patch("defis.web.telecharger", side_effect=web.AccesRefuse("Page privée ou accès refusé."))
    def test_canva_prive(self, telecharger):
        self.poster(ressource_lien=["https://www.canva.com/design/x/edit"])
        ressource = self.evt.ressources.get()
        self.assertEqual(ressource.analyse, A.INACCESSIBLE)
        self.assertIn("export PDF", ressource.message_analyse)
        self.assertFalse(ressource.est_exploitable)

    def test_lien_interne_refuse(self):
        self.assertContains(self.poster(ressource_lien=["http://127.0.0.1:8000/admin/"]), "port", status_code=400)
        self.assertContains(self.poster(ressource_lien=["http://10.0.0.1/"]), "internes", status_code=400)
        self.assertFalse(Ressource.objects.exists())

    @patch("defis.web.telecharger", return_value={**PAGE, "contenu": b'{"title": "Django"}'})
    def test_transcription_fournie_pour_une_video(self, telecharger):
        self.poster(ressource_lien=["https://youtu.be/abc"])
        ressource = self.evt.ressources.get()
        self.assertEqual(ressource.analyse, A.PARTIELLE)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("defis:ressource_modifier", args=[ressource.pk]), {
                "titre": "Vidéo", "type": "VIDEO", "url": ressource.url, "description": "", "texte_fourni": TEXTE,
            })
        ressource.refresh_from_db()
        self.assertEqual(ressource.analyse, A.TERMINEE)
        self.assertIn("Django", ressource.extraits.first().texte)

    def test_modifier_sans_relancer_puis_remplacer(self):
        self.poster(ressource_fichier=[fichier("cours.txt", TEXTE.encode())])
        ressource = self.evt.ressources.get()
        url, ancien = reverse("defis:ressource_modifier", args=[ressource.pk]), ressource.fichier.name
        with patch("defis.ressources.extraction.lire_document") as lecture, self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {"titre": "Nouveau titre", "type": "DOCUMENT", "description": "Mis à jour"})
        self.assertFalse(lecture.called)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {"titre": "Nouveau titre", "type": "DOCUMENT", "description": "", "fichier": fichier("v2.txt", b"Un autre contenu de cours.")})
        ressource.refresh_from_db()
        self.assertEqual((ressource.titre, ressource.nom_original), ("Nouveau titre", "v2.txt"))
        self.assertIn("autre contenu", ressource.extraits.get().texte)
        self.assertFalse(ressource.fichier.storage.exists(ancien))

    def test_desactiver_puis_supprimer_sans_toucher_l_evenement(self):
        self.poster(ressource_fichier=[fichier("cours.txt", TEXTE.encode())])
        ressource = self.evt.ressources.get()
        defi = self.defi(self.evt)
        defi.references.create(ressource=ressource, source=ressource.titre, citation="x")
        action, chemin = reverse("defis:ressource_action", args=[ressource.pk]), Path(ressource.fichier.path)
        self.client.post(action, {"action": "desactiver"})
        ressource.refresh_from_db()
        self.assertFalse(ressource.active)
        self.client.post(action, {"action": "supprimer"})
        self.assertFalse(Ressource.objects.exists())
        self.assertFalse(chemin.exists())
        self.assertTrue(Evenement.objects.filter(pk=self.evt.pk).exists())
        self.assertEqual(defi.references.get().source, "cours")

    def test_echec_puis_relance(self):
        with patch("defis.ressources.extraction.lire_document", side_effect=RuntimeError):
            self.poster(ressource_fichier=[fichier("cours.txt", TEXTE.encode())])
        ressource = self.evt.ressources.get()
        self.assertEqual(ressource.analyse, A.ECHEC)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("defis:ressource_action", args=[ressource.pk]), {"action": "analyser"})
        ressource.refresh_from_db()
        self.assertEqual((ressource.analyse, ressource.essais), (A.TERMINEE, 2))

    def test_telechargement_protege(self):
        self.poster(ressource_fichier=[fichier("cours.txt", TEXTE.encode())])
        url = reverse("defis:ressource_fichier", args=[self.evt.ressources.get().pk])
        rep = self.client.get(url)
        self.assertEqual(b"".join(rep.streaming_content), TEXTE.encode())
        self.assertIn("attachment", rep["Content-Disposition"])
        self.assertEqual(rep["X-Content-Type-Options"], "nosniff")
        for utilisateur, statut in ((self.autre_admin, 403), (self.alice, 403)):
            self.connecter(utilisateur)
            self.assertEqual(self.client.get(url).status_code, statut)

    def test_permissions_de_gestion(self):
        ressource, defi = self.ressource(self.evt), self.defi(self.evt)
        cibles = [
            ("get", "studio", self.evt), ("get", "etat", self.evt), ("get", "ressources", self.evt), ("post", "ressources", self.evt),
            ("post", "configurer", self.evt), ("post", "generer", self.evt), ("post", "publier", self.evt),
            ("get", "verifications", self.evt), ("get", "resultats", self.evt), ("post", "ressource_action", ressource),
            ("get", "ressource_modifier", ressource), ("get", "defi_modifier", defi), ("get", "defi_apercu", defi),
            ("post", "defi_action", defi),
        ]
        for utilisateur in (self.alice, self.autre_admin):
            self.connecter(utilisateur)
            for methode, nom, objet in cibles:
                with self.subTest(nom=nom, utilisateur=utilisateur.email):
                    self.assertEqual(getattr(self.client, methode)(reverse(f"defis:{nom}", args=[objet.pk])).status_code, 403)
        self.evt.co_organisateurs.add(self.autre_admin)
        self.assertEqual(self.client.get(reverse("defis:studio", args=[self.evt.pk])).status_code, 200)


class CreationTests(BaseDefis):
    def setUp(self):
        super().setUp()
        self.connecter(self.admin)
        self.url = reverse("evenements:creer")

    def donnees(self, **kwargs):
        debut = timezone.localtime() + timedelta(days=5)
        return {
            "titre": "Formation Django", "categorie": "FORMATION", "description": TEXTE, "mode": "PRESENTIEL", "lieu": "Amphi A",
            "date_evenement": debut.strftime("%Y-%m-%dT%H:%M"), "date_fin": (debut + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
            "lien_visio": "", "capacite": "50", "action": "publier", **kwargs,
        }

    def test_formulaire_affiche_le_composant(self):
        rep = self.client.get(self.url)
        self.assertContains(rep, 'name="ressource_fichier"')
        self.assertContains(rep, "Activer les défis")

    @patch("defis.web.telecharger", side_effect=web.AccesRefuse("Site introuvable."))
    def test_creation_avec_ressources_et_defis(self, telecharger):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, self.donnees(
                ressource_fichier=[fichier("cours.pdf", pdf())], ressource_lien=["https://exemple.org/x"],
                defis_active="on", defis_nombre="3", defis_difficulte="", defis_moment="TOUJOURS",
            ))
        evenement = Evenement.objects.get(titre="Formation Django")
        self.assertEqual({r.analyse for r in evenement.ressources.all()}, {A.TERMINEE, A.INACCESSIBLE})
        config = evenement.configuration_defis
        self.assertEqual((config.active, config.nombre, config.moment), (True, 3, "TOUJOURS"))
        self.assertIn("QCM", config.types)
        self.assertFalse(Defi.objects.exists())

    def test_creation_sans_ressource_ni_defi(self):
        self.client.post(self.url, self.donnees())
        evenement = Evenement.objects.get(titre="Formation Django")
        self.assertFalse(evenement.ressources.exists())
        self.assertFalse(ConfigurationDefis.objects.exists())

    def test_ressources_gardees_si_le_formulaire_est_incomplet(self):
        rep = self.client.post(self.url, self.donnees(titre="", ressource_fichier=[fichier("cours.txt", TEXTE.encode())]))
        ressource = Ressource.objects.get()
        self.assertIsNone(ressource.evenement)
        self.assertContains(rep, f'name="ressource_attente" value="{ressource.pk}"')
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, self.donnees(ressource_attente=[ressource.pk]))
        ressource.refresh_from_db()
        self.assertEqual((ressource.evenement.titre, ressource.analyse), ("Formation Django", A.TERMINEE))

    def test_ressource_en_attente_d_un_autre_compte_ignoree(self):
        autre = Ressource.objects.create(titre="Secret", url="https://exemple.org/", ajoutee_par=self.autre_admin)
        self.client.post(self.url, self.donnees(ressource_attente=[autre.pk]))
        autre.refresh_from_db()
        self.assertIsNone(autre.evenement)

    def test_fichier_refuse_bloque_la_creation(self):
        rep = self.client.post(self.url, self.donnees(ressource_fichier=[fichier("x.exe", b"MZ")]))
        self.assertContains(rep, "format refusé")
        self.assertFalse(Evenement.objects.filter(titre="Formation Django").exists())

    def test_attente_purgee(self):
        ancienne = Ressource.objects.create(titre="Ancienne", url="https://exemple.org/", ajoutee_par=self.admin)
        Ressource.objects.filter(pk=ancienne.pk).update(created_at=timezone.now() - timedelta(days=2))
        ressources.purger_attente()
        self.assertFalse(Ressource.objects.exists())

    def test_panne_du_stockage_sans_perte_de_l_evenement(self):
        with patch("defis.creation.ressources.ajouter", side_effect=OSError):
            self.client.post(self.url, self.donnees(ressource_fichier=[fichier("cours.txt", TEXTE.encode())]))
        self.assertTrue(Evenement.objects.filter(titre="Formation Django").exists())
