import io
import shutil
import tempfile
import zipfile
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from defis.models import ConfigurationDefis, Defi, Difficulte, ExtraitRessource, Moment, Question, Ressource, TypeDefi
from evenements.models import Participation
from evenements.tests import BaseEvenementTest, creer_evenement
from users.models import User

Q = Question.Type
PHRASE = "Le modèle Django décrit une table de la base de données et ses colonnes."
TEXTE = (
    f"{PHRASE} Une vue reçoit la requête puis renvoie une réponse. "
    "Le gabarit produit la page HTML affichée au visiteur. La migration applique les changements du modèle à la base."
)
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def pdf(texte=TEXTE):
    from reportlab.pdfgen import canvas

    sortie = io.BytesIO()
    page = canvas.Canvas(sortie)
    for i, ligne in enumerate(texte.split(". ")):
        page.drawString(40, 780 - 20 * i, ligne)
    page.save()
    return sortie.getvalue()


def _zip(pieces):
    sortie = io.BytesIO()
    with zipfile.ZipFile(sortie, "w") as archive:
        for nom, contenu in {"[Content_Types].xml": "<Types/>", **pieces}.items():
            archive.writestr(nom, contenu)
    return sortie.getvalue()


def docx(texte=TEXTE, **autres):
    return _zip({"word/document.xml": f"<w:document {W}><w:body><w:p><w:r><w:t>{texte}</w:t></w:r></w:p></w:body></w:document>", **autres})


def pptx(texte=TEXTE):
    p = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    return _zip({
        "ppt/presentation.xml": f'<p:presentation {p} {r}><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": '<Relationships><Relationship Id="rId1" Target="slides/slide1.xml"/></Relationships>',
        "ppt/slides/slide1.xml": f"<p:sld {p} {a}><a:p><a:r><a:t>{texte}</a:t></a:r></a:p></p:sld>",
    })


def fichier(nom, contenu):
    return SimpleUploadedFile(nom, contenu)


class BaseDefis(BaseEvenementTest):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.autre_admin = User.objects.create_user(
            email="autre@dochub.test", password=cls.mdp, first_name="Omar", last_name="Autre", role=User.Role.ADMIN,
        )

    def setUp(self):
        super().setUp()
        dossier = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, dossier, True)
        reglages = override_settings(DEFIS_STOCKAGE=dossier, DEFIS_ANTIVIRUS="")
        reglages.enable()
        self.addCleanup(reglages.disable)

    def evenement(self, **kwargs):
        debut = timezone.now() - timedelta(hours=5)
        valeurs = {"cree_par": self.admin, "date_evenement": debut, "description": TEXTE}
        return creer_evenement(**{**valeurs, **kwargs})

    def inscrire(self, evenement, *utilisateurs):
        for u in utilisateurs:
            Participation.objects.create(evenement=evenement, utilisateur=u, statut=Participation.Statut.CONFIRMEE)

    def activer(self, evenement, **kwargs):
        valeurs = {"active": True, "types": ["QCM"], "nombre": 1, "moment": Moment.APRES, "difficulte": "FACILE", **kwargs}
        return ConfigurationDefis.objects.create(evenement=evenement, **valeurs)

    def ressource(self, evenement, texte=TEXTE, **kwargs):
        ressource = Ressource.objects.create(**{
            "evenement": evenement, "titre": "Support", "analyse": Ressource.Analyse.TERMINEE, "url": "https://exemple.org/cours",
            "type": Ressource.Type.SITE, "ajoutee_par": self.admin, **kwargs,
        })
        ExtraitRessource.objects.create(ressource=ressource, ordre=1, repere="Page 1", texte=texte)
        return ressource

    def defi(self, evenement, questions=("QCM",), **kwargs):
        defi = Defi.objects.create(**{
            "evenement": evenement, "type": TypeDefi.ETAPES, "titre": "Modèles", "consigne": "Répondez.",
            "difficulte": Difficulte.FACILE, "statut": Defi.Statut.PUBLIE, "publie_le": timezone.now(), "confiance": 95, **kwargs,
        })
        for ordre, type_question in enumerate(questions, start=1):
            self.question(defi, ordre, type_question)
        return defi

    def question(self, defi, ordre, type_question):
        contenus = {
            Q.QCM: ({"choix": [{"id": "a", "texte": "Une table"}, {"id": "b", "texte": "Une page"}, {"id": "c", "texte": "Un style"}],
                     "multiple": False}, {"bonnes": ["a"]}, [], 2),
            Q.VRAI_FAUX: ({}, {"vrai": True}, [], 1),
            Q.ASSOCIATION: ({"gauche": [{"id": "g1", "texte": "Modèle"}, {"id": "g2", "texte": "Vue"}],
                             "droite": [{"id": "d1", "texte": "Table"}, {"id": "d2", "texte": "Requête"}]},
                            {"paires": {"g1": "d1", "g2": "d2"}}, [], 2),
            Q.CLASSEMENT: ({"elements": [{"id": "e1", "texte": "Un"}, {"id": "e2", "texte": "Deux"}, {"id": "e3", "texte": "Trois"}]},
                           {"ordre": ["e2", "e1", "e3"]}, [], 3),
            Q.COURTE: ({}, {"acceptees": ["La migration"]}, [{"libelle": "Nomme la migration", "points": 2}], 2),
            Q.OUVERTE: ({}, {"acceptees": []}, [{"libelle": "Rôle du modèle", "points": 2}, {"libelle": "Exemple", "points": 1}], 3),
        }
        options, solution, criteres, points = contenus[type_question]
        return Question.objects.create(
            defi=defi, ordre=ordre, type=type_question, enonce=f"Énoncé {ordre} ?", options=options, solution=solution,
            criteres=criteres, points=points, explication=f"CORRIGE-{ordre}", notion=f"notion {ordre}",
        )


def question_ia(**kwargs):
    return {
        "type": "QCM", "enonce": "Que décrit le modèle Django ?", "notion": "modèle",
        "choix": [{"texte": "Une table", "correct": True}, {"texte": "Une feuille de style", "correct": False}],
        "affirmation_vraie": False, "paires": [], "ordre": [], "reponses_acceptees": [], "criteres": [], "points": 1,
        "explication": "Le modèle décrit une table.", "passage": "P1", "citation": PHRASE, **kwargs,
    }


def defi_ia(titre="Les modèles", questions=None, **kwargs):
    return {
        "type": "QCM", "difficulte": "FACILE", "titre": titre, "consigne": "Choisissez.", "contexte": "", "explication": "",
        "questions": [question_ia()] if questions is None else questions, **kwargs,
    }


def reponse_ia(*defis, adapte=True, raison=""):
    return {"adapte": adapte, "raison": raison, "defis": list(defis)}
