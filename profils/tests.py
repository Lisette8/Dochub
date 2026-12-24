import io
import shutil
import tempfile
from unittest import skipUnless

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from users.models import User
from users.testing import make_user

from .extraction import analyser, extraire_texte, fusionner
from .forms import FicheForm, FormationForm
from .models import FicheProfil
from .views import SESSION_IMPORT

MEDIA_TEST = tempfile.mkdtemp(prefix="insighthub-profils-test-")

LIGNES_CV = """Amal Ben Ali
Étudiante en génie logiciel
amal@example.tn | +216 22 345 678 | Tunis

PROFIL
Étudiante passionnée par le développement web et l'intelligence artificielle.

FORMATION
2022 - 2025 Licence en génie logiciel
Institut Supérieur d'Informatique (ISI) Tunis
2021 Baccalauréat Mathématiques - Lycée Pilote de Tunis

EXPÉRIENCES PROFESSIONNELLES
2024 Stage développeur web chez Vermeg
• Développement d'une application Django et React
2023 Stage d'été - Tunisie Telecom
• Analyse de données avec Python et Power BI

PROJETS
DocHub : plateforme documentaire avec Django, Oracle et Docker (2025)
Chatbot RAG : assistant de questions sur des documents avec Python

COMPÉTENCES
Python, Java, Django, React, SQL, Docker, Git

QUALITÉS
Travail en équipe, Rigueur, Curiosité

CENTRES D'INTÉRÊT
Hackathons, Lecture, Photographie

OBJECTIF PROFESSIONNEL
Intégrer une équipe data en stage de fin d'études.""".splitlines()


def cv_pdf():
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    tampon = io.BytesIO()
    page = canvas.Canvas(tampon, pagesize=A4)
    y = 800
    for ligne in LIGNES_CV:
        page.setFont("Helvetica", 11)
        page.drawString(60, y, ligne)
        y -= 18
    page.save()
    return tampon.getvalue()


def cv_png():
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(cv_pdf())
    image = document[0].render(scale=2).to_pil()
    document.close()
    tampon = io.BytesIO()
    image.save(tampon, format="PNG")
    return tampon.getvalue()


def tesseract_installe():
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def donnees_formulaire(**autres):
    donnees = {
        "compte-first_name": "Amal", "compte-last_name": "Ben Ali",
        "titre": "Étudiante en génie logiciel", "telephone": "+216 22 345 678", "ville": "Tunis",
        "resume": "Passionnée de web.", "domaine_principal": "Génie logiciel",
        "domaines_secondaires": "Développement web\nIntelligence artificielle",
        "competences_techniques": "Python, Django\nReact; Docker\npython",
        "competences_personnelles": "Rigueur", "centres_interet": "Lecture",
        "apprentissages": "Cloud et DevOps", "objectifs": "Devenir ingénieure.",
        "formations-TOTAL_FORMS": "2", "formations-INITIAL_FORMS": "0",
        "formations-MIN_NUM_FORMS": "0", "formations-MAX_NUM_FORMS": "15",
        "formations-0-diplome": "Licence en génie logiciel", "formations-0-etablissement": "ISI",
        "formations-0-annee_debut": "2022", "formations-0-annee_fin": "2025",
        "formations-1-diplome": "", "formations-1-DELETE": "on",
        "experiences-TOTAL_FORMS": "1", "experiences-INITIAL_FORMS": "0",
        "experiences-MIN_NUM_FORMS": "0", "experiences-MAX_NUM_FORMS": "20",
        "experiences-0-poste": "Stagiaire", "experiences-0-organisation": "Vermeg",
        "experiences-0-type_contrat": "STAGE", "experiences-0-annee_debut": "2024", "experiences-0-en_cours": "on",
        "experiences-0-annee_fin": "2025",
        "projets-TOTAL_FORMS": "1", "projets-INITIAL_FORMS": "0",
        "projets-MIN_NUM_FORMS": "0", "projets-MAX_NUM_FORMS": "20",
        "projets-0-titre": "DocHub", "projets-0-technologies": "Django\nOracle",
        "projets-0-lien": "https://example.tn/dochub",
    }
    donnees.update(autres)
    return donnees


@override_settings(MEDIA_ROOT=MEDIA_TEST)
class FicheProfilTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TEST, ignore_errors=True)

    def setUp(self):
        self.amal = make_user()
        self.bob = make_user()
        self.admin = make_user(role=User.Role.ADMIN)
        self.client.force_login(self.amal)

    def test_anonyme_redirige_vers_connexion(self):
        self.client.logout()
        for nom in ("fiche", "modifier", "importer", "pdf", "image", "document"):
            reponse = self.client.get(reverse(f"profils:{nom}"))
            self.assertEqual(reponse.status_code, 302)
            self.assertIn(reverse("users:login"), reponse["Location"])

    def test_administrateur_a_sa_fiche(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("profils:fiche")), "Remplir le formulaire")
        self.assertEqual(self.client.get(reverse("profils:modifier")).status_code, 200)
        reponse = self.client.post(reverse("profils:modifier"), donnees_formulaire())
        self.assertRedirects(reponse, reverse("profils:fiche"))
        self.assertTrue(FicheProfil.objects.filter(utilisateur=self.admin).exists())
        self.assertEqual(self.client.get(reverse("profils:pdf"))["Content-Type"], "application/pdf")

    def test_lien_menu_pour_tous_les_comptes(self):
        lien = f'href="{reverse("profils:fiche")}"'
        self.assertContains(self.client.get(reverse("users:dashboard")), lien)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("users:dashboard")), lien)
        self.assertNotContains(self.client.get(reverse("users:dashboard")), "Fiches profil")

    def test_fiche_vide_propose_deux_methodes(self):
        reponse = self.client.get(reverse("profils:fiche"))
        self.assertContains(reponse, "Remplir le formulaire")
        self.assertContains(reponse, "Importer mon CV")

    def test_enregistrement_complet(self):
        reponse = self.client.post(reverse("profils:modifier"), donnees_formulaire())
        self.assertRedirects(reponse, reverse("profils:fiche"))
        fiche = FicheProfil.objects.get(utilisateur=self.amal)
        self.assertEqual(fiche.competences_techniques, ["Python", "Django", "React", "Docker"])
        self.assertEqual(fiche.domaines_secondaires, ["Développement web", "Intelligence artificielle"])
        self.assertEqual(len(fiche.formations), 1)
        self.assertEqual(fiche.formations[0]["annee_debut"], 2022)
        self.assertTrue(fiche.experiences[0]["en_cours"])
        self.assertIsNone(fiche.experiences[0]["annee_fin"])
        self.assertEqual(fiche.projets[0]["technologies"], ["Django", "Oracle"])
        self.assertEqual(fiche.manquants, [("identite", "Photo de profil")])
        self.assertEqual(fiche.pourcentage, 92)
        page = self.client.get(reverse("profils:fiche"))
        self.assertContains(page, "Licence en génie logiciel")
        self.assertContains(page, "Photo de profil")

    def test_chaque_utilisateur_ne_voit_que_sa_fiche(self):
        self.client.post(reverse("profils:modifier"), donnees_formulaire())
        self.client.force_login(self.bob)
        page = self.client.get(reverse("profils:fiche"))
        self.assertNotContains(page, "Licence en génie logiciel")
        self.assertContains(page, "Remplir le formulaire")
        self.assertFalse(FicheProfil.objects.get(utilisateur=self.bob).formations)

    def test_erreurs_de_saisie(self):
        reponse = self.client.post(reverse("profils:modifier"), donnees_formulaire(**{
            "formations-0-annee_fin": "2020", "telephone": "abc", "projets-0-lien": "javascript:alert(1)",
        }))
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, "L&#x27;année de fin précède l&#x27;année de début.")
        self.assertContains(reponse, "Numéro de téléphone invalide.")
        self.assertContains(reponse, "Adresse web invalide.")
        self.assertFalse(FicheProfil.objects.get(utilisateur=self.amal).formations)

    def test_liste_trop_longue(self):
        form = FicheForm(data={"competences_personnelles": "\n".join(f"Q{i}" for i in range(25))})
        self.assertFalse(form.is_valid())
        self.assertIn("competences_personnelles", form.errors)

    def test_formation_en_cours_efface_la_fin(self):
        form = FormationForm(data={"diplome": "Master", "annee_debut": "2025", "annee_fin": "2027", "en_cours": "on"})
        self.assertTrue(form.is_valid())
        self.assertIsNone(form.cleaned_data["annee_fin"])

    def test_analyse_texte_cv(self):
        donnees = analyser("\n".join(LIGNES_CV))
        self.assertEqual(donnees["titre"], "Étudiante en génie logiciel")
        self.assertEqual(donnees["telephone"], "+216 22 345 678")
        self.assertEqual(donnees["domaine_principal"], "Génie logiciel")
        self.assertIn("Développement web", donnees["domaines_secondaires"])
        self.assertEqual([f["diplome"] for f in donnees["formations"]],
                         ["Licence en génie logiciel", "Baccalauréat Mathématiques"])
        self.assertEqual(donnees["formations"][0]["annee_fin"], 2025)
        self.assertEqual(donnees["experiences"][0]["organisation"], "Vermeg")
        self.assertEqual(donnees["experiences"][1]["organisation"], "Tunisie Telecom")
        self.assertEqual([p["titre"] for p in donnees["projets"]], ["DocHub", "Chatbot RAG"])
        self.assertIn("Django", donnees["competences_techniques"])
        self.assertEqual(donnees["competences_personnelles"], ["Travail en équipe", "Rigueur", "Curiosité"])
        self.assertEqual(donnees["centres_interet"], ["Hackathons", "Lecture", "Photographie"])
        self.assertTrue(donnees["objectifs"].startswith("Intégrer"))

    def test_fusion_garde_les_saisies_existantes(self):
        fiche = FicheProfil.objects.create(utilisateur=self.amal, titre="Mon titre", competences_techniques=["Python"])
        valeurs = fusionner(fiche, analyser("\n".join(LIGNES_CV)))
        self.assertEqual(valeurs["titre"], "Mon titre")
        self.assertEqual(valeurs["competences_techniques"].count("Python"), 1)
        self.assertIn("Django", valeurs["competences_techniques"])

    def test_import_pdf_puis_verification(self):
        fichier = SimpleUploadedFile("mon-cv.pdf", cv_pdf(), content_type="application/pdf")
        reponse = self.client.post(reverse("profils:importer"), {"fichier": fichier})
        self.assertRedirects(reponse, reverse("profils:modifier"))
        fiche = FicheProfil.objects.get(utilisateur=self.amal)
        self.assertEqual(fiche.cv_nom_original, "mon-cv.pdf")
        self.assertEqual(fiche.cv_methode, "PDF")
        self.assertIn("Vermeg", fiche.cv_texte)
        self.assertFalse(fiche.formations)
        page = self.client.get(reverse("profils:modifier"))
        self.assertContains(page, "À vérifier")
        self.assertContains(page, 'value="Licence en génie logiciel"')
        self.assertEqual(self.client.get(reverse("profils:document"))["Content-Type"], "application/pdf")
        self.client.post(reverse("profils:annuler_import"))
        self.assertNotIn(SESSION_IMPORT, self.client.session)

    def test_remplacer_et_supprimer_le_document(self):
        self.client.post(reverse("profils:importer"), {"fichier": SimpleUploadedFile("a.pdf", cv_pdf())})
        ancien = FicheProfil.objects.get(utilisateur=self.amal).cv_fichier.name
        self.client.post(reverse("profils:importer"), {"fichier": SimpleUploadedFile("b.pdf", cv_pdf())})
        fiche = FicheProfil.objects.get(utilisateur=self.amal)
        self.assertNotEqual(fiche.cv_fichier.name, ancien)
        self.assertFalse(fiche.cv_fichier.storage.exists(ancien))
        self.client.post(reverse("profils:supprimer_document"))
        fiche.refresh_from_db()
        self.assertFalse(fiche.cv_fichier)
        self.assertEqual(self.client.get(reverse("profils:document")).status_code, 404)

    def test_import_refuse_les_autres_formats(self):
        reponse = self.client.post(reverse("profils:importer"), {
            "fichier": SimpleUploadedFile("cv.pdf", b"ceci n'est pas un pdf", content_type="application/pdf"),
        })
        self.assertContains(reponse, "Format non accepté : PDF, JPG, JPEG ou PNG.")
        self.assertFalse(FicheProfil.objects.get(utilisateur=self.amal).cv_fichier)

    @skipUnless(tesseract_installe(), "Tesseract OCR non installé")
    def test_import_image_avec_ocr(self):
        texte, methode = extraire_texte(cv_png(), "png")
        self.assertEqual(methode, "OCR")
        self.assertEqual(analyser(texte)["experiences"][0]["organisation"], "Vermeg")

    def test_exports_pdf_et_image(self):
        self.client.post(reverse("profils:modifier"), donnees_formulaire())
        tampon = io.BytesIO()
        Image.new("RGB", (60, 40), (35, 56, 168)).save(tampon, format="PNG")
        self.amal.photo.save("photo.png", io.BytesIO(tampon.getvalue()))
        pdf = self.client.get(reverse("profils:pdf"))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF-"))
        self.assertIn("attachment", pdf["Content-Disposition"])
        image = self.client.get(reverse("profils:image"))
        self.assertEqual(image["Content-Type"], "image/png")
        self.assertEqual(Image.open(io.BytesIO(image.content)).format, "PNG")

    def test_donnees_pour_l_ia(self):
        self.client.post(reverse("profils:modifier"), donnees_formulaire())
        donnees = FicheProfil.objects.get(utilisateur=self.amal).donnees_ia()
        self.assertEqual(donnees["domaine_principal"], "genie logiciel")
        self.assertIn("oracle", donnees["competences_techniques"])
        self.assertEqual(donnees["competences_techniques"].count("django"), 1)
        self.assertGreaterEqual(donnees["annees_experience"], 0)
        self.assertIn("Vermeg", donnees["texte"])

    def test_menu_fiche_profil_en_premier(self):
        page = self.client.get(reverse("users:dashboard")).content.decode()
        self.assertLess(page.index("Ma fiche profil</a>"), page.index("Tableau de bord</a>"))

    def test_admin_voit_les_fiches_des_utilisateurs(self):
        self.client.post(reverse("profils:modifier"), donnees_formulaire())
        self.client.post(reverse("profils:importer"), {"fichier": SimpleUploadedFile("cv-amal.pdf", cv_pdf())})
        self.client.force_login(self.admin)
        liste = self.client.get(reverse("users:user_list"))
        self.assertContains(liste, reverse("profils:admin_fiche", args=[self.amal.pk]))
        self.assertContains(liste, reverse("profils:admin_fiche", args=[self.bob.pk]))
        self.assertContains(liste, reverse("profils:admin_fiche", args=[self.admin.pk]))
        self.assertContains(liste, "Non remplie")
        vides = self.client.get(reverse("users:user_list"), {"fiche": "vide"})
        self.assertContains(vides, self.bob.email)
        self.assertNotContains(vides, self.amal.email)
        remplies = self.client.get(reverse("users:user_list"), {"fiche": "incomplet"})
        self.assertContains(remplies, self.amal.email)
        self.assertNotContains(remplies, self.bob.email)
        self.assertEqual(self.client.get(reverse("users:user_list"), {"fiche": "x"}).status_code, 200)
        fiche = self.client.get(reverse("profils:admin_fiche", args=[self.amal.pk]))
        self.assertContains(fiche, "Licence en génie logiciel")
        self.assertNotContains(fiche, reverse("profils:modifier"))
        self.assertContains(self.client.get(reverse("profils:admin_fiche", args=[self.bob.pk])), "pas encore rempli")
        self.assertFalse(FicheProfil.objects.filter(utilisateur=self.bob).exists())
        self.assertEqual(self.client.get(reverse("profils:admin_pdf", args=[self.amal.pk]))["Content-Type"],
                         "application/pdf")
        self.assertEqual(self.client.get(reverse("profils:admin_image", args=[self.amal.pk]))["Content-Type"],
                         "image/png")
        self.assertEqual(self.client.get(reverse("profils:admin_document", args=[self.amal.pk]))["Content-Type"],
                         "application/pdf")
        self.assertRedirects(self.client.get(reverse("profils:admin_fiche", args=[self.admin.pk])),
                             reverse("profils:fiche"))
        autre_admin = make_user(role=User.Role.ADMIN)
        self.assertContains(self.client.get(reverse("profils:admin_fiche", args=[autre_admin.pk])), "pas encore rempli")
        self.assertEqual(self.client.get(reverse("profils:admin_fiche", args=[999999])).status_code, 404)

    def test_utilisateur_simple_sans_acces_admin(self):
        for nom in ("admin_fiche", "admin_pdf", "admin_document"):
            self.assertEqual(self.client.get(reverse(f"profils:{nom}", args=[self.bob.pk])).status_code, 403)

    def test_oeil_mot_de_passe_present(self):
        self.client.logout()
        self.assertContains(self.client.get(reverse("users:login")), "mdp-oeil")
