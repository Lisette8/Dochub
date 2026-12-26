# Défis intelligents (application `defis`)

## Parcours

1. L'organisateur ajoute des ressources : dans le formulaire « Nouvel événement » (section V) ou avec « Ajouter des ressources » sur la fiche, la gestion et le studio. Les deux parcours utilisent `templates/defis/_ressources_champs.html` et `defis/ressources.py`.
2. Chaque ressource est analysée en arrière-plan (`extraction.py`, `web.py`). Le texte est découpé en passages avec leur page, diapositive ou section.
3. L'organisateur active et règle les défis dans l'« AI Challenge Studio », puis lance « Générer les challenges avec l'IA ». Tout arrive en brouillon.
4. Il relit, modifie, refuse ou régénère, puis publie sa sélection. Les inscrits reçoivent une notification.
5. Les participants inscrits répondent depuis l'onglet « Défis ». La correction est automatique, ou proposée par l'IA pour les réponses rédigées.

## Fichiers

| Fichier | Rôle |
| --- | --- |
| `models.py` | Ressources, configuration, défis versionnés, questions, tentatives, réponses, journal |
| `permissions.py` | Gestion : créateur et co-organisateurs. Participation : inscription confirmée |
| `ressources.py` | Validation (extension, contenu réel, taille, macros, antivirus), stockage privé, analyse |
| `web.py` | Lecture des liens protégée contre les accès aux adresses internes |
| `extraction.py` | PDF (avec OCR), DOCX, PPTX, TXT, DOC et PPT, pages web, métadonnées des vidéos |
| `ia.py` | Client du service d'IA (API compatible OpenAI) |
| `generation.py` | Configuration initiale, choix des passages, demande à l'IA, contrôle des citations |
| `publication.py` | Publication, désactivation, duplication, versions, historique |
| `participation.py` | Accès, moments, tentatives, limite de temps, difficulté adaptative |
| `correction.py` | Correction automatique, aide de l'IA, vérification humaine |
| `statistiques.py` | Statistiques et classement |
| `creation.py` | Ressources et défis dans la création d'un événement |

## Variables d'environnement

| Variable | Valeur par défaut | Rôle |
| --- | --- | --- |
| `DEFIS_IA_CLE` | vide | Clé du service d'IA, à garder dans `.env` |
| `DEFIS_IA_URL` | selon la clé | Adresse du service : Groq si la clé commence par `gsk_`, sinon Gemini |
| `DEFIS_IA_MODELE` | selon la clé | `openai/gpt-oss-120b` avec Groq, `gemini-3.5-flash-lite` avec Gemini |
| `DEFIS_IA_ACTIVE` | `True` | Coupe toute utilisation de l'IA |
| `DEFIS_IA_CORRECTION` | `True` | À `False`, les réponses rédigées vont toutes en vérification humaine |
| `DEFIS_SEUIL_CONFIANCE` | `70` | Confiance minimale, en %, pour accepter la note proposée |
| `DEFIS_IA_DELAI` | `120` | Attente maximale d'une réponse, en secondes |
| `DEFIS_IA_CARACTERES` | `24000` (`7000` avec Groq) | Texte envoyé au maximum par demande |
| `DEFIS_IA_LOT` | `4` (`2` avec Groq) | Défis demandés par appel |
| `DEFIS_IA_JETONS` | `0` (`3500` avec Groq) | Longueur maximale d'une réponse ; `0` laisse le service décider |
| `DEFIS_IA_REFLEXION` | vide (`low` avec Groq) | Valeur de `reasoning_effort` envoyée au service |
| `DEFIS_TAILLE_MAX_MO` | `20` | Taille maximale d'un fichier |
| `DEFIS_ANTIVIRUS` | `clamscan` | Commande utilisée si elle est installée |
| `DEFIS_STOCKAGE` | `stockage_prive/` | Dossier privé des fichiers |
| `DEFIS_ASYNCHRONE` | `True` | Analyse et génération en arrière-plan |

## Règles

- Une question sans citation retrouvée dans un passage baisse la confiance du défi. Un défi sans aucune citation retrouvée est écarté.
- Avec la seule description de l'événement, la confiance est plafonnée à 55 % et le brouillon est signalé.
- Les bonnes réponses restent sur le serveur. Elles apparaissent après la soumission, quand il ne reste plus de tentative.
- Un défi publié ne se modifie pas : on crée une nouvelle version, et l'ancienne garde ses tentatives.
- La difficulté adaptative conseille un défi, sans jamais en bloquer un ni changer une note.
- Aucun nom ni adresse e-mail n'est ajouté aux demandes envoyées à l'IA. Le texte des ressources et des réponses rédigées est envoyé.
- Une vidéo n'est jamais analysée : seuls son titre et ses métadonnées sont lus, sauf si une transcription est collée.

## Tests

```
docker compose exec -e DB_ENGINE=sqlite web python manage.py test defis
```
