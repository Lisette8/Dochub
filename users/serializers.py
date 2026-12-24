from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from . import double_auth
from .double_auth import CODE_SECOURS_MAX
from .forms import CREATION_STATUTS, EMAIL_MAX, NAME_MAX, clean_new_email, clean_person_name

User = get_user_model()


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "email", "first_name", "last_name", "role", "statut", "suspendu_jusqua", "is_active", "date_joined", "last_login"]
        read_only_fields = fields


class AdminCreateUserSerializer(serializers.Serializer):
    """US-05 via l'API : mêmes contrôles de saisie que le formulaire de la page."""

    first_name = serializers.CharField(max_length=NAME_MAX)
    last_name = serializers.CharField(max_length=NAME_MAX)
    email = serializers.EmailField(max_length=EMAIL_MAX)
    role = serializers.ChoiceField(choices=User.Role.choices, default=User.Role.UTILISATEUR)
    statut = serializers.ChoiceField(choices=CREATION_STATUTS, default=User.Statut.OUVERT)

    @staticmethod
    def _run(check, value):
        try:
            return check(value)
        except DjangoValidationError as e:
            raise serializers.ValidationError(e.messages)

    def validate_first_name(self, v):
        return self._run(clean_person_name, v)

    def validate_last_name(self, v):
        return self._run(clean_person_name, v)

    def validate_email(self, v):
        return self._run(clean_new_email, v)


class TokenAvecCodeSerializer(TokenObtainPairSerializer):
    """Jetons JWT : pour un compte avec double authentification, le mot de passe ne suffit pas,
    il faut aussi « code » (code de l'application ou code de secours)."""

    code = serializers.CharField(required=False, allow_blank=True, write_only=True, max_length=CODE_SECOURS_MAX)

    def validate(self, attrs):
        data = super().validate(attrs)  # vérifie l'e-mail et le mot de passe (self.user)
        if self.user.totp_actif:
            code = attrs.get("code", "")
            if not code:
                raise AuthenticationFailed("Double authentification activée : ajoutez le champ « code » "
                                           "(code de l'application ou code de secours).", "code_2fa_requis")
            if not double_auth.verifier_code(self.user, code):
                raise AuthenticationFailed("Code de double authentification incorrect.", "code_2fa_invalide")
        return data
