# Détecteur d'inscriptions suspectes (AI Registration Fraud Detector)

Outil d'assistance à l'administrateur. Il ne prend jamais de décision : aucune inscription n'est acceptée, mise en attente ou refusée sans l'action d'un administrateur habilité.

## Architecture

| Fichier | Rôle |
|---|---|
| `models.py` | TentativeInscription, AlerteTechnique, AnalyseInscription, EvaluationParticipant, RectificationEvaluation, JournalAudit |
| `texte.py` | Normalisation, termes, correspondances approchées, similarité sémantique |
| `coherence.py` | Indicateur « Adéquation profil / événement » |
| `clarification.py` | Analyse du sens de la réponse à la question facultative |
| `historique.py` | Indicateur « Historique de participation » |
| `technique.py` | Indicateur « Risque technique » et règles de détection |
| `permissions.py` | Qui peut examiner, qui peut évaluer |
| `service.py` | Orchestration, calcul en arrière-plan, décisions, journal |
| `views.py`, `forms.py`, `urls.py` | Interfaces d'administration et réponse du participant |

## Trois indicateurs indépendants

1. **Adéquation profil / événement** : chaque partie de la fiche profil (domaines, présentation, compétences, formations, expériences, projets, objectifs d'apprentissage, centres d'intérêt) est comparée au profil recherché de l'événement (domaine, objectifs, compétences visées, niveau, public, prérequis), par mots et par sens (modèle MiniLM multilingue déjà utilisé par la recherche sémantique). États : Cohérence élevée, Cohérence pertinente, Cohérence à clarifier, Informations insuffisantes. Un domaine différent n'est jamais un motif de refus. Une fiche vide donne « Informations insuffisantes », jamais un soupçon.
2. **Historique de participation** : présences pointées et évaluations factuelles des organisateurs. Un point négatif isolé reste « Point d'attention isolé » ; « À examiner » exige au moins deux événements distincts. Les évaluations de plus de deux ans pèsent moitié moins.
3. **Risque technique** : règles configurables. Une adresse réseau partagée est affichée comme contexte, jamais comme indice.

Aucun score global. Les pourcentages sont des estimations, pas des probabilités de fraude.

## Règles techniques (valeurs par défaut)

| Règle | Fenêtre | Seuil | Gravité |
|---|---|---|---|
| Rafale de tentatives | 60 s | 5 | Moyenne |
| Volume élevé | 600 s | 20 | Moyenne |
| Échecs répétés | 300 s | 5 | Faible |
| Rythme extrêmement régulier | 6 actions min. | intervalle ≤ 10 s, variation ≤ 15 % | Élevée |
| Inscriptions / désinscriptions en boucle | 600 s | 4 alternances | Faible |
| Afflux sur un événement | 60 s | 30 comptes | Élevée |

Variables `.env` : `DETECTEUR_RAFALE_FENETRE`, `DETECTEUR_RAFALE_SEUIL`, `DETECTEUR_VOLUME_FENETRE`, `DETECTEUR_VOLUME_SEUIL`, `DETECTEUR_ECHECS_FENETRE`, `DETECTEUR_ECHECS_SEUIL`, `DETECTEUR_AFFLUX_FENETRE`, `DETECTEUR_AFFLUX_SEUIL`, `DETECTEUR_ASYNCHRONE`, `DETECTEUR_PROXY_DE_CONFIANCE` (à True seulement derrière un proxy qui renseigne X-Forwarded-For).

Isolation Forest n'est pas utilisé : trop peu de données d'inscription pour l'entraîner, résultats non explicables à l'administrateur, et dépendance scikit-learn supplémentaire. Les règles donnent une explication chiffrée pour chaque alerte.

## Confidentialité et robustesse

- Adresses IP et navigateurs stockés uniquement sous forme d'empreinte salée (SHA-256 avec SECRET_KEY, 32 caractères).
- Aucune donnée n'est envoyée à un service externe : le modèle tourne localement.
- Aucune inférence sensible (âge, origine, santé…) : seules les données professionnelles de la fiche sont lues.
- Les évaluations ne sont visibles que par l'administrateur qui les a rédigées sur ses propres événements ; le participant ne voit jamais les indicateurs.
- Si l'analyse échoue, l'inscription n'est jamais bloquée : l'analyse passe en « Erreur » et peut être relancée.
- Journal d'audit des analyses, consultations, décisions, demandes de précisions, évaluations et rectifications, sans contenu confidentiel.

## Permissions

- Examiner et décider : créateur de l'événement et co-organisateurs.
- Évaluer : uniquement le créateur, après la fin de l'événement, pour un participant confirmé et pointé présent. Toute modification exige un motif et crée une version.

## Tests

`docker compose exec web python manage.py test detecteur`
