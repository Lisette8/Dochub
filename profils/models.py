from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from .referentiel import normaliser


def chemin_cv(instance, nom):
    extension = nom.rsplit(".", 1)[-1].lower() if "." in nom else "pdf"
    return f"profils/cv/{uuid4().hex}.{extension}"


ETATS_FICHE = [("complet", "Complète"), ("incomplet", "Incomplète"), ("vide", "Non remplie")]


def etat_fiche(fiche):
    if fiche is None or fiche.est_vide:
        return "vide"
    return "complet" if fiche.est_complet else "incomplet"


class FicheProfil(models.Model):
    utilisateur = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="fiche_profil", verbose_name="utilisateur",
    )
    titre = models.CharField("titre professionnel", max_length=150, blank=True)
    telephone = models.CharField("téléphone", max_length=30, blank=True)
    ville = models.CharField("ville", max_length=100, blank=True)
    resume = models.TextField("à propos", blank=True)
    domaine_principal = models.CharField("domaine principal", max_length=120, blank=True)
    domaines_secondaires = models.JSONField("domaines secondaires", default=list, blank=True)
    formations = models.JSONField("parcours académique", default=list, blank=True)
    experiences = models.JSONField("expériences professionnelles", default=list, blank=True)
    projets = models.JSONField("projets", default=list, blank=True)
    competences_techniques = models.JSONField("compétences techniques", default=list, blank=True)
    competences_personnelles = models.JSONField("compétences personnelles", default=list, blank=True)
    centres_interet = models.JSONField("centres d'intérêt", default=list, blank=True)
    apprentissages = models.JSONField("domaines d'apprentissage souhaités", default=list, blank=True)
    objectifs = models.TextField("objectifs professionnels", blank=True)
    cv_fichier = models.FileField("CV importé", upload_to=chemin_cv, blank=True)
    cv_nom_original = models.CharField("nom du fichier importé", max_length=255, blank=True)
    cv_importe_le = models.DateTimeField("importé le", null=True, blank=True)
    cv_methode = models.CharField("méthode d'extraction", max_length=20, blank=True)
    cv_texte = models.TextField("texte extrait du CV", blank=True)
    cree_le = models.DateTimeField("créée le", auto_now_add=True)
    modifie_le = models.DateTimeField("modifiée le", auto_now=True)

    class Meta:
        verbose_name = "fiche profil"
        verbose_name_plural = "fiches profil"

    def __str__(self):
        return f"Fiche de {self.utilisateur.get_full_name()}"

    def criteres(self):
        u = self.utilisateur
        return [
            ("identite", "Photo de profil", bool(u.photo)),
            ("identite", "Titre professionnel", bool(self.titre.strip())),
            ("identite", "À propos", bool(self.resume.strip())),
            ("domaines", "Domaine principal", bool(self.domaine_principal.strip())),
            ("domaines", "Domaines secondaires", bool(self.domaines_secondaires)),
            ("formations", "Parcours académique", bool(self.formations)),
            ("experiences", "Expériences ou projets", bool(self.experiences or self.projets)),
            ("competences", "Au moins 3 compétences techniques", len(self.competences_techniques) >= 3),
            ("competences", "Compétences personnelles", bool(self.competences_personnelles)),
            ("interets", "Centres d'intérêt", bool(self.centres_interet)),
            ("interets", "Domaines d'apprentissage", bool(self.apprentissages)),
            ("objectifs", "Objectifs professionnels", bool(self.objectifs.strip())),
        ]

    @property
    def manquants(self):
        return [(section, libelle) for section, libelle, ok in self.criteres() if not ok]

    @property
    def pourcentage(self):
        criteres = self.criteres()
        return round(100 * sum(1 for *_, ok in criteres if ok) / len(criteres))

    @property
    def est_complet(self):
        return not self.manquants

    @property
    def est_vide(self):
        return not any([
            self.titre, self.resume, self.domaine_principal, self.domaines_secondaires, self.formations,
            self.experiences, self.projets, self.competences_techniques, self.competences_personnelles,
            self.centres_interet, self.apprentissages, self.objectifs,
        ])

    def donnees_ia(self):
        def liste(valeurs):
            vues, resultat = set(), []
            for valeur in valeurs:
                cle = normaliser(valeur)
                if cle and cle not in vues:
                    vues.add(cle)
                    resultat.append(cle)
            return resultat

        technologies = [t for p in self.projets for t in p.get("technologies", [])]
        domaines = liste([self.domaine_principal, *self.domaines_secondaires])
        competences = liste([*self.competences_techniques, *technologies])
        morceaux = [
            self.titre, self.resume, self.domaine_principal, ", ".join(self.domaines_secondaires),
            " ".join(f"{f.get('diplome', '')} {f.get('domaine', '')} {f.get('etablissement', '')}" for f in self.formations),
            " ".join(f"{e.get('poste', '')} {e.get('organisation', '')} {e.get('description', '')}" for e in self.experiences),
            " ".join(f"{p.get('titre', '')} {p.get('description', '')}" for p in self.projets),
            ", ".join(self.competences_techniques), ", ".join(self.competences_personnelles),
            ", ".join(self.centres_interet), ", ".join(self.apprentissages), self.objectifs,
        ]
        return {
            "utilisateur_id": self.utilisateur_id,
            "titre": self.titre,
            "domaine_principal": normaliser(self.domaine_principal),
            "domaines": domaines,
            "competences_techniques": competences,
            "competences_personnelles": liste(self.competences_personnelles),
            "centres_interet": liste(self.centres_interet),
            "apprentissages": liste(self.apprentissages),
            "objectifs": self.objectifs,
            "formations": self.formations,
            "experiences": self.experiences,
            "projets": self.projets,
            "nb_experiences": len(self.experiences),
            "nb_projets": len(self.projets),
            "annees_experience": self.annees_experience(),
            "pourcentage_completude": self.pourcentage,
            "est_complet": self.est_complet,
            "cv_importe": bool(self.cv_fichier),
            "texte": " \n".join(m.strip() for m in morceaux if m and m.strip()),
            "modifie_le": self.modifie_le.isoformat() if self.modifie_le else None,
        }

    def annees_experience(self):
        annee_courante = timezone.localdate().year
        total = 0
        for e in self.experiences:
            debut = e.get("annee_debut")
            fin = annee_courante if e.get("en_cours") else (e.get("annee_fin") or debut)
            if isinstance(debut, int) and isinstance(fin, int) and fin >= debut:
                total += fin - debut
        return total


@receiver(post_delete, sender=FicheProfil)
def _effacer_cv(sender, instance, **kwargs):
    if instance.cv_fichier:
        instance.cv_fichier.delete(save=False)
