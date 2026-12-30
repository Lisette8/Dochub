# Module Documents : guide pour l'équipe

Responsable : Yassine Babay. Ce guide explique comment installer, utiliser et modifier le module Documents et son assistant IA.

Pour les réglages fins de la recherche, voir le guide technique (en anglais) : [RAG_SETUP.md](RAG_SETUP.md).

## 1. À quoi sert le module

- Déposer, modifier, remplacer et supprimer des documents PDF, Markdown ou texte.
- Les retrouver par nom, type ou thématique, et les prévisualiser avant de les télécharger.
- Conserver l'historique des versions d'un document.
- Obtenir un résumé automatique de chaque document.
- Poser une question à un assistant, qui répond à partir des documents et cite ses sources.

## 2. État des user stories

| Story | Contenu | État |
|---|---|---|
| US-07 | Déposer un document avec ses métadonnées | Fait |
| US-08 | Consulter la liste des documents | Fait (voir `USER_SHOW_DOCUMENT_LIST`, section 3) |
| US-09 | Modifier et supprimer un document | Fait |
| US-19 | Service IA côté backend, avec un endpoint de démonstration | Fait |
| US-24 | Remplacer un document en gardant l'historique | Fait |
| US-25 | Rechercher et filtrer les documents | Fait |
| US-37 | Indexer les documents et les actualités en arrière-plan | **Partiel** : les documents sont indexés en arrière-plan, mais pas les actualités |
| US-39 | Résumé automatique | Fait |
| US-44 | Prévisualiser un document | Fait |
| US-60 | Assistant avec citation des sources | **Partiel** : il répond sur les documents, pas sur les actualités |
| US-61 | Suivi de la conversation | Fait |

## 3. Installation

Suivez d'abord le `README.md` du projet pour installer Docker et créer le fichier `.env`. Ajoutez ensuite les réglages du module.

### 3.1 Compléter `.env`

| Variable | Valeur | Obligatoire |
|---|---|---|
| `QDRANT_URL` | Adresse `https://…` de votre cluster Qdrant Cloud | Oui, pour la recherche |
| `QDRANT_API_KEY` | Clé de ce cluster | Oui, pour la recherche |
| `QDRANT_COLLECTION` | Un nom **propre à chaque développeur**, par exemple `dochub_prenom` | Oui, pour la recherche |
| `DOCUMENT_LLM_API_KEY` | Clé Groq | Non. Sans clé, l'assistant affiche les extraits trouvés et il n'y a pas de résumé |
| `USER_SHOW_DOCUMENT_LIST` | `true` pour afficher la liste des documents aux utilisateurs | Non. Attention : `.env.example` contient `false` |

Ne partagez jamais votre `.env` et ne l'ajoutez jamais à Git.

> **Ne partagez pas une même collection Qdrant entre plusieurs bases Oracle.** Les passages sont rangés par numéro de document. Le document n° 5 d'un développeur remplacerait donc celui d'un autre.

### 3.2 Démarrer

```bash
docker compose up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py reindex_rag
```

La première recherche est plus lente, car les modèles de recherche sont téléchargés une seule fois.

### 3.3 Après avoir récupéré du nouveau code

| Ce qui a changé | Commande |
|---|---|
| Code Python, gabarits, JS ou CSS | Aucune : le serveur se recharge. Faites Ctrl+F5 dans le navigateur |
| Migrations | `docker compose exec web python manage.py migrate` |
| `.env` | `docker compose up -d --force-recreate web` |
| `requirements.txt` ou `Dockerfile` | `docker compose up -d --build --force-recreate web` |
| Extraction ou découpage (`rag/extractor.py`, `rag/chunker.py`) | `docker compose exec web python manage.py reindex_rag` |

Si vous déplacez ou renommez le dossier du projet, recréez aussi le conteneur : sinon il cherche encore le code à l'ancien emplacement.

> **N'utilisez jamais `docker compose down -v`** : cette commande supprime la base Oracle locale.

## 4. Guide par rôle

### Utilisateur

| Je veux… | Où |
|---|---|
| Poser une question | `/documents/` ou `/documents/assistant/` |
| Poser une question de suivi (« et au sprint 1 ? ») | Dans la même conversation. L'assistant comprend le contexte des 3 derniers échanges |
| Interroger un document précis | Écrire son titre exact entre guillemets : De quoi parle « Guide RH » ? |
| Voir les sources d'une réponse | « Afficher les sources » (repliées par défaut) |
| Replier une réponse longue | « Réduire la réponse », puis « Afficher la réponse » |
| Retrouver la discussion après avoir changé de page | Elle reste affichée jusqu'à la déconnexion (20 derniers échanges) |
| Repartir de zéro | Bouton « Nouvelle conversation » |
| Filtrer les documents | `/documents/`, sous l'assistant |
| Voir un document sans le télécharger | Icône en forme d'œil |

L'assistant peut se tromper : vérifiez une information importante dans la source citée. La limite est de 10 questions par minute et par personne.

### Administrateur

| Je veux… | Où |
|---|---|
| Déposer un document | `/documents/gestion/`, « Déposer un document » (20 Mo au maximum) |
| Remplacer un fichier | Fiche du document, « Modifier les métadonnées », puis choisir le nouveau fichier |
| Retrouver une ancienne version | Fiche du document, « Historique des versions » |
| Refaire un résumé | Fiche du document, « Régénérer le résumé » |
| Réindexer ou tester la recherche | `/documents/qdrant/` |

Pour revenir à une ancienne version, téléchargez-la puis redéposez-la comme nouveau fichier.

## 5. Comment ça marche

### Quand un document est déposé ou remplacé

La page répond dès la fin de l'étape 1. Les étapes suivantes se font en arrière-plan, un document à la fois (`DocumentApp/background.py`), et la gestion affiche « Traitement en cours… ».

1. Django enregistre le document dans Oracle. Si le fichier est remplacé, l'ancien est gardé dans l'historique.
2. `rag/extractor.py` lit le texte. Les tableaux avec bordures sont lus case par case.
3. `rag/chunker.py` découpe le texte en passages, sans couper une ligne de tableau.
4. `rag/embedder.py` transforme chaque passage en vecteurs sur la machine locale, puis les envoie dans Qdrant.
5. Groq écrit le résumé à partir des 6000 premiers caractères.

Une panne de Qdrant ou de Groq n'empêche pas d'enregistrer le document. L'erreur est écrite dans les logs.

### Quand une question est posée

1. Si c'est une question de suivi, Groq la réécrit pour qu'elle se comprenne seule. La page affiche alors « Question comprise : … ».
2. `DocumentApp/rag_search.py` cherche les passages par le sens et par les mots exacts, puis combine les deux classements.
3. Pour une question qui attend une liste (« les stories de… »), toutes les lignes de tableau correspondantes du meilleur document sont ajoutées.
4. `rag/llm.py` envoie la question et les passages à Groq, qui rédige la réponse avec ses sources.
5. Si Groq est indisponible, la page affiche les extraits trouvés.

### Où modifier quoi

| Fichier | Rôle |
|---|---|
| `DocumentApp/models.py` | Tables `Document` et `DocumentVersion` |
| `DocumentApp/views.py` | Pages, aperçu, versions, résumé |
| `DocumentApp/signals.py` | Actions lancées après un enregistrement ou une suppression |
| `DocumentApp/background.py` | Exécution de ces actions en arrière-plan |
| `DocumentApp/rag.py` | Indexation et résumé d'un document |
| `DocumentApp/rag_search.py` | Recherche et choix des sources |
| `DocumentApp/assistant_views.py` | Réception des questions |
| `DocumentApp/qdrant_admin.py`, `DocumentApp/views_qdrant.py` | Page des collections vectorielles |
| `rag/llm.py` | Appels à Groq et consignes données à l'IA |
| `static/js/assistant.js`, `static/css/assistant.css` | Interface de l'assistant |

Après une modification de `assistant.js`, augmentez le numéro `?v=` dans `templates/DocumentApp/_assistant_chat.html` et dans le test qui le vérifie. Les navigateurs chargent ainsi la nouvelle version.

## 6. Utiliser le module depuis un autre module

Exemple : rechercher des passages dans les documents.

```python
from DocumentApp.rag_search import QDRANT_ERRORS, search_passages

try:
    passages = search_passages("comment réinitialiser mon mot de passe", top_k=5)
except QDRANT_ERRORS:
    passages = []  # La recherche est indisponible : la page doit rester utilisable.
```

Chaque passage contient notamment `document_id`, `title`, `url`, `page`, `text` et `score`.

Pour créer un lien vers un document : `{% url 'DocumentApp:apercu' document.pk %}` ou `{% url 'DocumentApp:telecharger' document.pk %}`.

Le module Statistiques compte les téléchargements grâce au nom de route `DocumentApp:telecharger` : ne le renommez pas. Un aperçu n'est pas compté.

## 7. Tests

```bash
docker compose exec web python manage.py test DocumentApp --settings=insighthub.settings_test --parallel 4
```

- `insighthub.settings_test` utilise SQLite en mémoire, car l'utilisateur Oracle ne peut pas créer de base de test.
- Aucun test ne doit appeler Groq ou Qdrant. Un garde-fou au début de `DocumentApp/tests.py` bloque les appels à Groq et exécute tout de suite les tâches d'arrière-plan ; pour Qdrant, simulez la réponse avec `patch`.

Pour voir les passages trouvés pour une question, sans appeler Groq :

```bash
docker compose exec web python manage.py rag_probe "votre question"
```

## 8. Dépannage

| Problème | Solution |
|---|---|
| `can't open file '/app/manage.py'` | Le dossier du projet a été déplacé : `docker compose up -d --force-recreate web` |
| `ORA-00942` ou `ORA-00904` sur une table du module | Migration manquante : `docker compose exec web python manage.py migrate DocumentApp` |
| La liste des documents n'apparaît pas | Mettez `USER_SHOW_DOCUMENT_LIST=true` dans `.env`, puis recréez le conteneur `web` |
| « Quota atteint, réessayez dans une minute » | Limite gratuite de Groq : attendez une minute |
| « La génération IA est indisponible » | Vérifiez `DOCUMENT_LLM_API_KEY` dans `.env`, puis les logs |
| Un document n'est pas trouvé par l'assistant | Lancez `reindex_rag` et lisez son bilan. Un PDF scanné, sans texte, ne peut pas être indexé |
| `The read operation timed out` pendant `reindex_rag` | Relancez avec des lots plus petits : `docker compose exec -e RAG_BATCH_SIZE=16 web python manage.py reindex_rag` |
| « Traitement en cours… » a disparu, mais le document n'est pas trouvé | Le traitement a échoué ou le serveur a redémarré : lisez les logs, puis lancez `reindex_rag` |
| Un document n'a pas de résumé | Fiche du document, « Générer le résumé » |

Pour lire les logs : `docker compose logs --tail 50 web`.

## 9. Confidentialité et limites connues

- **Groq reçoit du texte des documents** : le début du fichier pour le résumé, et les passages utiles pour une réponse. Les e-mails et les téléphones reconnus sont masqués, mais pas les noms ni le reste du texte. Ne déposez pas de document confidentiel sans l'accord de l'équipe.
- **Qdrant Cloud stocke le texte des passages.**
- **Avec `DEBUG=True`, les fichiers sont accessibles sans connexion** par leur adresse directe `/media/…`. Ce point vient de `insighthub/urls.py` et doit être réglé avant une mise en ligne.
- Un tableau **sans bordures** dans un PDF est moins bien lu.
- Une question de type liste cherche dans un seul document à la fois.
- Les traitements en arrière-plan sont gardés en mémoire : un arrêt du serveur les annule. Celery (US-20) sera nécessaire avec plusieurs serveurs.
- Supprimer un document efface son historique dans la base, mais ses fichiers restent dans `media/`.
