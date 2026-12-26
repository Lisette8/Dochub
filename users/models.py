from uuid import uuid4

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone


class UserManager(BaseUserManager):
    """Gestionnaire d'utilisateurs : l'email remplace le nom d'utilisateur."""

    use_in_migrations = True

    def get_by_natural_key(self, username):
        # Connexion insensible à la casse : majuscules et minuscules sont équivalentes
        # (admin Django, JWT et API passent tous par ici).
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": username.strip()})

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("L'adresse email est obligatoire.")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("role", User.Role.UTILISATEUR)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields["role"] = User.Role.ADMIN
        extra_fields["is_superuser"] = True
        return self._create_user(email, password, **extra_fields)


class User(AbstractUser):
    """Compte de la plateforme DocHub (classe « Compte » du diagramme de classes).

    - connexion par email (pas de nom d'utilisateur) ;
    - deux rôles : Utilisateur et Administrateur ;
    - statut du compte (diagramme de classes : OUVERT / BLOQUÉ / FERMÉ, + SUSPENDU) ;
      seul un compte « Ouvert » peut se connecter (is_active est déduit du statut).

    Statuts :
      OUVERT   : compte normal, connexion autorisée ;
      SUSPENDU : interdit de connexion jusqu'à `suspendu_jusqua`, puis rouvert automatiquement ;
      BLOQUE   : interdit de connexion jusqu'à ce qu'un admin le rouvre (sécurité, abus) ;
      FERME    : compte fermé / désactivé (US-22), plus de connexion.
    """

    class Role(models.TextChoices):
        UTILISATEUR = "UTILISATEUR", "Utilisateur"
        ADMIN = "ADMIN", "Administrateur"

    class Statut(models.TextChoices):
        OUVERT = "OUVERT", "Ouvert"
        SUSPENDU = "SUSPENDU", "Suspendu"
        BLOQUE = "BLOQUE", "Bloqué"
        FERME = "FERME", "Fermé"

    username = None
    email = models.EmailField("adresse email", unique=True)
    first_name = models.CharField("prénom", max_length=150)
    last_name = models.CharField("nom", max_length=150)
    role = models.CharField(
        "rôle", max_length=20, choices=Role.choices, default=Role.UTILISATEUR
    )
    statut = models.CharField(
        "statut du compte", max_length=10, choices=Statut.choices, default=Statut.OUVERT
    )
    suspendu_jusqua = models.DateTimeField(
        "suspendu jusqu'au", null=True, blank=True,
        help_text="Obligatoire pour le statut « Suspendu » : le compte se rouvre automatiquement après cette date.",
    )
    photo = models.FileField(
        "photo de profil", upload_to="photos/", blank=True,
        help_text="JPEG, PNG ou WebP. Affichée en haut à droite et dans le menu.",
    )
    motif_statut = models.CharField(
        "motif", max_length=255, blank=True,
        help_text="Raison de la suspension, du blocage ou de la fermeture (facultatif).",
    )
    # Double authentification (users/double_auth.py). La clé doit rester lisible : l'application
    # du téléphone et le serveur calculent le même code à partir d'elle.
    totp_actif = models.BooleanField("double authentification", default=False)
    totp_secret = models.CharField("clé de double authentification", max_length=64, blank=True, editable=False)
    totp_dernier_pas = models.BigIntegerField("dernier code utilisé", null=True, blank=True, editable=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

    objects = UserManager()

    class Meta:
        verbose_name = "utilisateur"
        verbose_name_plural = "utilisateurs"
        ordering = ["last_name", "first_name"]

    def __str__(self):
        return f"{self.get_full_name()} <{self.email}>"

    @property
    def is_admin(self):
        return self.role == self.Role.ADMIN

    @property
    def est_en_attente_activation(self):
        """Compte créé par un admin dont l'utilisateur n'a pas encore choisi son mot de passe."""
        return not self.has_usable_password()

    def clean(self):
        super().clean()
        if self.statut == self.Statut.SUSPENDU:
            if not self.suspendu_jusqua:
                raise ValidationError({"suspendu_jusqua": "Indiquez jusqu'à quand le compte est suspendu."})
            if self.suspendu_jusqua <= timezone.now():
                raise ValidationError({"suspendu_jusqua": "La date de fin de suspension doit être dans le futur."})

    def lever_suspension_si_expiree(self):
        """Rouvre le compte si sa suspension est terminée. Renvoie True si le compte a été rouvert."""
        if (self.statut == self.Statut.SUSPENDU and self.suspendu_jusqua
                and self.suspendu_jusqua <= timezone.now()):
            self.statut = self.Statut.OUVERT
            self.motif_statut = ""
            self.save()
            return True
        return False

    def save(self, *args, **kwargs):
        # Un Administrateur DocHub a aussi accès à l'interface /admin/ de Django ;
        # un compte repassé « Utilisateur » perd tous les droits d'administration.
        self.is_staff = self.role == self.Role.ADMIN
        if self.role != self.Role.ADMIN:
            self.is_superuser = False
        # Seul un compte « Ouvert » peut se connecter.
        self.is_active = self.statut == self.Statut.OUVERT
        if self.statut != self.Statut.SUSPENDU:
            self.suspendu_jusqua = None
        if self.statut == self.Statut.OUVERT:
            self.motif_statut = ""
        if self.email:
            self.email = self.email.lower()
        super().save(*args, **kwargs)

    def supprimer_photo(self, save=True):
        """Retire la photo de profil et efface le fichier."""
        if self.photo:
            self.photo.delete(save=False)
        self.photo = ""
        if save:
            self.save(update_fields=["photo"])


def nom_fichier_photo(extension):
    """Nom aléatoire : l'URL de la photo ne révèle ni le nom ni l'identifiant de l'utilisateur."""
    return f"{uuid4().hex}.{extension}"


@receiver(post_delete, sender=User)
def _effacer_photo_du_compte_supprime(sender, instance, **kwargs):
    if instance.photo:
        instance.photo.delete(save=False)


class CodeReinitialisation(models.Model):
    """Code à 6 chiffres envoyé par e-mail pour « Mot de passe oublié ».

    Le code n'est jamais enregistré en clair : seule son empreinte (hash) est stockée.
    Il expire après quelques minutes et n'accepte qu'un nombre limité d'essais.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="codes_reinitialisation",
                             verbose_name="compte")
    code_hash = models.CharField("empreinte du code", max_length=128)
    cree_le = models.DateTimeField("créé le", auto_now_add=True)
    expire_le = models.DateTimeField("expire le")
    tentatives = models.PositiveSmallIntegerField("essais", default=0)
    utilise = models.BooleanField("utilisé", default=False)

    class Meta:
        verbose_name = "code de réinitialisation"
        verbose_name_plural = "codes de réinitialisation"
        ordering = ["-cree_le"]

    def __str__(self):
        return f"Code pour {self.user.email} ({self.cree_le:%d/%m/%Y %H:%M})"


class CodeSecours(models.Model):
    """Code de secours à usage unique, si le téléphone de la double authentification est perdu.

    Comme pour CodeReinitialisation, seule l'empreinte (hash) du code est enregistrée.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="codes_secours", verbose_name="compte")
    code_hash = models.CharField("empreinte du code", max_length=128)
    cree_le = models.DateTimeField("créé le", auto_now_add=True)
    utilise = models.BooleanField("utilisé", default=False)

    class Meta:
        verbose_name = "code de secours"
        verbose_name_plural = "codes de secours"

    def __str__(self):
        return f"Code de secours de {self.user.email}"


class JournalSecurite(models.Model):
    """US-42 : journal des connexions échouées et des actions sensibles.

    Les connexions réussies sont déjà enregistrées par `statistiques.Activite`
    (Type.CONNEXION) et sont fusionnées à l'affichage sans duplication.
    Aucun mot de passe, code ou secret n'est jamais enregistré ici.
    """

    class Action(models.TextChoices):
        CONNEXION_REUSSIE = "CONNEXION_REUSSIE", "Connexion réussie"
        CONNEXION_ECHOUEE = "CONNEXION_ECHOUEE", "Connexion échouée"
        EMAIL_MODIFIE = "EMAIL_MODIFIE", "Adresse e-mail modifiée"
        MOT_DE_PASSE_MODIFIE = "MOT_DE_PASSE_MODIFIE", "Mot de passe modifié"
        DOUBLE_AUTH_ACTIVEE = "DOUBLE_AUTH_ACTIVEE", "Double authentification activée"
        DOUBLE_AUTH_DESACTIVEE = "DOUBLE_AUTH_DESACTIVEE", "Double authentification désactivée"
        SESSIONS_DECONNECTEES = "SESSIONS_DECONNECTEES", "Déconnexion des autres appareils"
        ACTION_ADMIN = "ACTION_ADMIN", "Action administrateur sur un compte"

    action = models.CharField("action", max_length=30, choices=Action.choices, db_index=True)
    utilisateur = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="journal_securite",
        verbose_name="compte concerné",
    )
    auteur = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="actions_securite_effectuees",
        verbose_name="effectué par",
    )
    email_cible = models.CharField("adresse e-mail", max_length=254, blank=True)
    adresse_ip = models.GenericIPAddressField("adresse IP", null=True, blank=True)
    details = models.CharField("détails", max_length=255, blank=True)
    cree_le = models.DateTimeField("date", default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "entrée du journal de sécurité"
        verbose_name_plural = "journal de sécurité"
        ordering = ["-cree_le"]

    def __str__(self):
        cible = self.email_cible or (self.utilisateur.email if self.utilisateur else "inconnu")
        return f"{self.get_action_display()} — {cible} ({self.cree_le:%d/%m/%Y %H:%M})"
