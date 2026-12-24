# Module Événements — InsightHub

Ce module permet de créer, publier et suivre les événements de l'organisation (ateliers, conférences, formations, réunions, hackathons, moments d'équipe). Les collaborateurs peuvent ensuite les trouver, s'y inscrire, recevoir des rappels et donner leur avis.

Il fonctionne avec Django 6, des templates rendus côté serveur et une base Oracle en production. SQLite sert pour les tests.

---

## Sommaire

1. [Fonctionnalités](#1-fonctionnalités)
2. [Écrans](#2-écrans)
3. [Architecture du code](#3-architecture-du-code)
4. [Modèle de données](#4-modèle-de-données)
5. [Routes (URL)](#5-routes-url)
6. [Recherche sémantique (IA-01)](#6-recherche-sémantique-ia-01)
7. [Cartes, lieux et vue 360°](#7-cartes-lieux-et-vue-360)
8. [Configuration (.env)](#8-configuration-env)
9. [Commandes](#9-commandes)
10. [Tests](#10-tests)
11. [Conventions de l'interface](#11-conventions-de-linterface)
12. [Recommandations « Pour vous » (IA-02)](#12-recommandations--pour-vous--ia-02)
13. [Suggestion de créneaux (IA-08)](#13-suggestion-de-créneaux-ia-08)

---

## 1. Fonctionnalités

| Code | Fonctionnalité | Résumé |
|---|---|---|
| EV-01 | Création et cycle de vie | Brouillon → Publié → Complet → Terminé, plus Annulé avec un motif. Un événement annulé peut être rétabli. |
| EV-02 | Inscription en un clic | Une seule inscription par personne. La capacité est vérifiée sous verrou : aucune sur-réservation n'est possible. |
| EV-03 | Calendrier | Vue mensuelle avec une couleur par catégorie et les inscriptions de l'utilisateur cochées. |
| EV-04 | Notifications et rappels | Rappels J-1 et H-2, alertes en cas de modification, d'annulation, de rétablissement ou de suppression. Notifications dans l'application, avec un e-mail en option. |
| EV-05 | Participants | Liste des inscrits, pointage des présences, exports CSV et XLSX, feuille d'émargement PDF. |
| EV-08 | Ajout à l'agenda en un clic | Bouton « Ajouter à mon agenda » sur la fiche et dans Mes inscriptions : fichier `.ics` (Outlook, Apple, Google) et lien direct Google Agenda. |
| EV-07 | Liste d'attente | Quand une place se libère, elle est proposée pendant 24 h à la personne suivante, avec un compte à rebours. |
| EV-10 | Recherche et filtres | Recherche plein texte et filtres combinables (catégorie, période, mode, places, mes inscriptions, statut), avec un lien partageable. |
| EV-11 | Avis après l'événement | Note de 1 à 5 et commentaire, modifiables pendant 7 jours. Seuls les participants pointés présents peuvent donner un avis. |
| EV-12 | Carte interactive des lieux | Carte des événements en présentiel, avec regroupement des marqueurs, une fiche par marqueur et un lien d'itinéraire. |
| IA-01 | Recherche sémantique | Trouve un événement par le sens de la requête, même sans mot commun (voir la [section 6](#6-recherche-sémantique-ia-01)). |
| IA-02 | Recommandations | Section « Pour vous » du tableau de bord et « Événements similaires » sur chaque fiche ([section 12](#12-recommandations--pour-vous--ia-02)). |
| IA-08 | Suggestion de créneaux | Trois créneaux proposés dans le formulaire de création ([section 13](#13-suggestion-de-créneaux-ia-08)). |
| — | Favoris | Bouton sur les cartes et la fiche, filtre « Mes favoris ». |
| — | Image de couverture | Image facultative (JPG, PNG ou WebP, 5 Mo au maximum) affichée sur les cartes, la fiche, le calendrier et Mes inscriptions. Sans image, un visuel aux couleurs de la catégorie est affiché. |
| — | Vue 360° du lieu | Street View du lieu depuis la fiche de l'événement. |
| — | Événements hybrides | Programme jour par jour, chaque jour en présentiel ou en ligne. |

---

## 2. Écrans

| Écran | URL | Public |
|---|---|---|
| Explorer (cartes d'événements, filtres, pagination) | `/evenements/` | Tous |
| Calendrier avec le panneau de l'événement choisi | `/evenements/?vue=mois` | Tous |
| Carte des lieux | `/evenements/?vue=carte` | Tous |
| Fiche d'un événement | `/evenements/<id>/` | Tous |
| Mes inscriptions (à venir, passées, annulées) | `/evenements/mes-inscriptions/` | Utilisateur |
| Notifications | `/evenements/notifications/` | Utilisateur |
| Gestion des événements (indicateurs, cycle de vie, tableau paginé par 10) | `/evenements/gestion/` | Administrateur |
| Nouvel événement et modification | `/evenements/gestion/creer/`, `/evenements/gestion/<id>/modifier/` | Administrateur |
| Participants et rappels | `/evenements/gestion/<id>/participants/` | Administrateur |

Les écrans suivent les maquettes du document « DocHub — Maquettes des interfaces — Module Événements ».

---

## 3. Architecture du code

```
evenements/
├── models.py              Evenement, Participation, Notification, AvisEvenement, EvenementEmbedding
├── views.py               Vues des pages et des actions (POST + CSRF)
├── urls.py                Routes du module (espace de noms « evenements »)
├── forms.py               EvenementForm (avec l'image de couverture), AnnulationForm, AvisForm
├── agenda.py              Fichier .ics et lien Google Agenda (EV-08)
├── recherche.py           Recherche plein texte, filtres, tris, liens des filtres (EV-10)
├── semantique.py          Embeddings, score hybride, indexation, mode dégradé (IA-01)
├── recommandation.py      Profil d'intérêt, scores, MMR, cache, événements similaires (IA-02)
├── creneaux.py            Historique de présence, conflits, classement des créneaux (IA-08)
├── signaux.py             Invalidation du cache des recommandations
├── donnees_factices.py    Données fictives de l'évaluation
├── inscriptions.py        Inscription, désinscription, liste d'attente, propositions de place (EV-02, EV-07)
├── services.py            Notifications, rappels, détection des changements, exports CSV/XLSX/PDF
├── avis.py                Règles des avis et invitations à noter (EV-11)
├── geocodage.py           Géocodage des lieux avec OpenStreetMap Nominatim et cache (EV-12)
├── admin.py               Administration Django
├── templatetags/
│   └── evenements_extras.py   Filtres d'affichage (dates, couleurs, cycle de vie…)
├── management/commands/
│   ├── envoyer_rappels.py     Rappels J-1/H-2, propositions expirées, invitations à noter
│   ├── indexer_evenements.py  Calcul des vecteurs de la recherche sémantique
│   ├── evaluer_recommandations.py  Precision@5 et Hit-rate@5 hors ligne
│   └── geocoder_evenements.py Coordonnées des lieux sans position
├── migrations/            0001 → 0006
├── tests.py               Tests fonctionnels du module
├── tests_semantique.py    Recherche sémantique avec un modèle factice, mode dégradé
├── tests_semantique_criteres.py  Critère d'acceptation IA-01 avec le vrai modèle
├── tests_recommandation.py  IA-02
├── tests_creneaux.py      IA-08
├── tests_carte.py         Carte, géocodage, vue 360°
└── tests_agenda_couverture.py  Agenda .ics et Google, image de couverture, pagination de la gestion

templates/evenements/
├── _styles.html           Tout le CSS du module (classes ev-, variables --ev-)
├── _onglets.html          Navigation Explorer / Calendrier / Mes inscriptions / Gestion
├── _inscription.html      Boutons d'inscription selon l'état
├── _places.html           Jauge des places
├── _carte_evenement.html  Carte d'un événement dans Explorer
├── _couverture.html       Image de couverture ou visuel de la catégorie
├── _chargement.html       Section chargée à la demande (attente, erreur, réessai)
├── _recommandations.html  Cartes recommandées avec leur raison
├── _favori.html           Bouton favori
├── _agenda.html           Boutons Google Agenda et .ics
├── _participants.html     Panneau des participants
├── _avis.html, _etoiles.html  Avis et étoiles
├── _carte_lieu.html       Carte du lieu, itinéraire et vue 360°
├── _leaflet.html          Chargement de Leaflet avec secours et fond de carte
├── liste.html             Explorer, calendrier et carte des lieux
├── detail.html            Fiche d'un événement
├── formulaire.html        Création et modification
├── gestion.html           Tableau d'administration
├── participants.html      Participants et rappels
├── mes_inscriptions.html, notifications.html, supprimer.html

static/vendor/leaflet/     Leaflet 1.9.4 et Leaflet.markercluster 1.5.3
```

---

## 4. Modèle de données

| Modèle | Rôle | Champs principaux |
|---|---|---|
| `Evenement` | Un événement | titre, description, catégorie (+ précision pour « Autre »), date de début et de fin, mode (PRESENTIEL, EN_LIGNE, HYBRIDE), lieu, latitude, longitude, lien de visio, programme hybride (JSON), image de couverture (facultative, dossier `media/evenements/couvertures/`), capacité (vide = illimitée), statut (BROUILLON, PUBLIE, ANNULE), motif et date d'annulation, créé par |
| `Participation` | Lien entre un utilisateur et un événement | statut (CONFIRMEE, LISTE_ATTENTE, PROPOSEE, ANNULEE), date d'inscription, expiration de la proposition, présent, rappels J-1/H-2 envoyés, invitation à noter envoyée. Unique par couple événement + utilisateur. |
| `Notification` | Alerte affichée dans la cloche | type (12 types), titre, message, lue, destinataire, événement |
| `AvisEvenement` | Avis d'un participant | note (1 à 5), commentaire, sentiment (réservé à IA-06) |
| `Favori` | Événement mis en favori | utilisateur, événement, date. Unique par couple. |
| `Consultation` | Fiche consultée | utilisateur, événement, nombre, dernière date. Unique par couple. |
| `EvenementEmbedding` | Vecteur de la recherche sémantique | vecteur (384 float32), modèle, empreinte SHA-256 du texte indexé |

Les états « Complet » et « Terminé » ne sont pas stockés : ils sont calculés à partir de la capacité et de la date de fin.

---

## 5. Routes (URL)

Toutes les routes sont préfixées par `/evenements/`. Leurs noms sont dans l'espace de noms `evenements:`.

| Nom | Chemin | Méthode |
|---|---|---|
| `liste` | `` | GET (`vue`, `mois`, `q`, `categorie`, `perso`, `periode`, `mode`, `places`, `mes`, `favoris`, `statut`, `tri`, `page`, `evt`) |
| `suggestions` | `suggestions/` | GET, JSON |
| `detail` | `<id>/` | GET |
| `ics` | `<id>/ics/` | GET, fichier `text/calendar` |
| `inscription`, `desinscription` | `<id>/inscription/`, `<id>/desinscription/` | POST |
| `confirmer_place`, `refuser_place` | `<id>/confirmer-place/`, `<id>/refuser-place/` | POST |
| `pour_vous` | `pour-vous/` | GET, fragment HTML, utilisateur non administrateur |
| `similaires` | `<id>/similaires/` | GET, fragment HTML |
| `favori` | `<id>/favori/` | POST, utilisateur non administrateur |
| `suggerer_creneaux` | `gestion/creneaux/` | POST, JSON, administrateur |
| `mes_inscriptions` | `mes-inscriptions/` | GET |
| `avis_enregistrer`, `avis_supprimer` | `<id>/avis/`, `<id>/avis/supprimer/` | POST |
| `notifications`, `notifications_tout_lire`, `notification_ouvrir` | `notifications/…` | GET / POST |
| `gestion` | `gestion/` | GET (`filtre`, `q`, `categorie`, `tri`, `page`) |
| `creer`, `modifier`, `supprimer` | `gestion/creer/`, `gestion/<id>/modifier/`, `gestion/<id>/supprimer/` | GET / POST |
| `publier`, `annuler`, `retablir` | `gestion/<id>/…/` | POST |
| `participants`, `export_participants` | `gestion/<id>/participants/`, `…/export.csv`, `.xlsx`, `.pdf` | GET |
| `presence`, `retirer` | `gestion/participations/<id>/…/` | POST |

---

## 6. Recherche sémantique (IA-01)

**Exemple.** La requête « atelier pour débuter en machine learning » trouve « Initiation à Scikit-learn » sans aucun mot commun.

**Fonctionnement**

1. **Texte indexé** : titre + catégorie + description + lieu, plus domaine, compétences visées et objectifs quand ils sont remplis.
2. **Indexation à l'enregistrement** : après chaque création ou modification, le vecteur est calculé en arrière-plan, après validation de la transaction, sans ralentir la page. Il est aussi recalculé au besoin pendant une recherche, si le texte a changé (empreinte SHA-256).
3. **À la recherche** : la requête est convertie en vecteur, puis comparée par similarité cosinus aux événements qui respectent déjà les filtres classiques (catégorie, période, mode, places…). C'est la recherche hybride.
4. **Score final** = 0,7 × similarité sémantique + 0,3 × score plein texte. Les mots vides (« pour », « des »…) sont ignorés dans le score plein texte.
5. **Seuil** : les résultats sous `EVENEMENTS_IA_SEUIL` (0,35 par défaut) sont écartés. Un événement qui contient tous les mots de la requête est toujours gardé.
6. **Tri** : « Pertinence » est le tri par défaut dès qu'une recherche est saisie.
7. **Bascule douce** : si le modèle ne se charge pas ou plante, la recherche classique EV-10 prend le relais sans erreur. Un nouvel essai a lieu 5 minutes plus tard.

**Modèle.** `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (multilingue, 384 dimensions), exécuté localement avec `fastembed` (ONNX, sans GPU). Il est téléchargé une fois dans `.modeles_ia/`. Aucun entraînement n'est fait, ce qui respecte l'exclusion « pas de modèle sur mesure » du CDC.

**Adaptation à Oracle.** Le cahier des charges cite PostgreSQL, pgvector et SearchRank, mais DocHub utilise Oracle. Les vecteurs sont donc stockés dans `EvenementEmbedding` (champ binaire) et la similarité cosinus est calculée en Python avec NumPy. Pour quelques milliers d'événements, cela prend quelques millisecondes. Le score plein texte remplace SearchRank par la proportion de mots de la requête trouvés dans l'événement.

**Critère d'acceptation.** Sur 10 requêtes de test, l'événement attendu doit être dans le top 3 au moins 8 fois. Il est vérifié par `tests_semantique_criteres.py` avec le vrai modèle (résultat obtenu : 9 sur 10). Ce test est ignoré si le modèle n'est pas disponible.

---

## 7. Cartes, lieux et vue 360°

- **Formulaire** : le bouton « Carte » du champ Lieu ouvre une fenêtre de recherche de lieu. Elle utilise OpenStreetMap et Nominatim sans clé, ou Google Maps si `GOOGLE_MAPS_API_KEY` est renseignée.
- **Géocodage automatique** : un lieu saisi sans position est géocodé à l'enregistrement (cache de 30 jours).
- **Carte des lieux (EV-12)** : `/evenements/?vue=carte` affiche les marqueurs regroupés, une fiche par marqueur et un lien d'itinéraire.
- **Fiche** : carte du lieu, liens Itinéraire et Google Maps.
- **Vue 360°** : avec une clé Google, Street View s'ouvre dans une fenêtre du site. Sans clé, Street View s'ouvre dans un nouvel onglet.
- **Robustesse** : Leaflet est chargé depuis `static/` puis depuis unpkg en secours. Le fond de carte passe sur CARTO si OpenStreetMap refuse les tuiles.

**Agenda (EV-08).** `GET /evenements/<id>/ics/` renvoie un fichier iCalendar (RFC 5545, bibliothèque `icalendar`) avec le titre, les dates en UTC, le lieu, la description et le lien vers la fiche DocHub. Le lien Google Agenda est construit avec `action=TEMPLATE&text=…&dates=…&details=…&location=…`. Sans heure de fin, l'événement dure 1 h dans l'agenda.

---

## 8. Configuration (.env)

| Variable | Défaut | Rôle |
|---|---|---|
| `EVENEMENTS_IA_ACTIVE` | `True` | Active la recherche sémantique |
| `EVENEMENTS_IA_MODELE` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | Modèle d'embeddings |
| `EVENEMENTS_IA_CACHE` | `.modeles_ia` | Dossier du modèle téléchargé |
| `EVENEMENTS_IA_SEUIL` | `0.35` | Score minimal d'un résultat |
| `RECO_DEMI_VIE_JOURS` | `90` | Nombre de jours au bout duquel une interaction vaut la moitié |
| `RECO_CONTENU`, `RECO_COLLABORATIF`, `RECO_POPULARITE` | `0.6`, `0.3`, `0.1` | Poids du score final |
| `RECO_MMR_LAMBDA` | `0.7` | 1 = pertinence seule, plus bas = plus de diversité |
| `RECO_CACHE_SECONDES` | `600` | Durée du cache des recommandations |
| `CRENEAUX_POIDS_PRESENCE`, `CRENEAUX_POIDS_CONFLIT` | `0.7`, `0.3` | Poids du score d'un créneau |
| `CRENEAUX_JOURS` | `0,1,2,3,4,5` | Jours proposés (0 = lundi) |
| `CRENEAUX_HEURE_OUVERTURE`, `CRENEAUX_HEURE_FERMETURE` | `8`, `22` | Plage horaire proposée |
| `GOOGLE_MAPS_API_KEY` | vide | Clé Google (facultative) : carte Google et vue 360° intégrée |
| `GOOGLE_MAPS_MAP_ID` | `DEMO_MAP_ID` | Identifiant de carte Google |
| `EVENEMENTS_GEOCODAGE_ACTIF` | `True` | Géocodage automatique des lieux |
| `EVENEMENTS_GEOCODAGE_PAYS` | `tn` | Pays privilégié pour le géocodage |
| `EVENEMENTS_CARTE_CENTRE` | `36.8065,10.1815` | Centre par défaut des cartes (Tunis) |

---

## 9. Commandes

```bash
docker compose exec web python manage.py migrate
docker compose exec web python manage.py envoyer_rappels
docker compose exec web python manage.py indexer_evenements
docker compose exec web python manage.py geocoder_evenements
docker compose exec web python manage.py evaluer_recommandations
```

- `envoyer_rappels` : rappels J-1/H-2, propositions de place expirées et invitations à noter. Ces actions sont aussi déclenchées automatiquement, au plus toutes les 5 minutes, quand les pages sont consultées.
- `indexer_evenements` : calcule les vecteurs de tous les événements et vérifie que le modèle se charge. En cas d'échec, la commande s'arrête avec un message d'erreur.
- `evaluer_recommandations` : crée des données fictives, mesure le moteur, puis annule tout. `--conserver` les garde pour une démonstration, `--supprimer` les efface, `--graine` et `--utilisateurs` règlent le jeu.
- `geocoder_evenements` : ajoute les coordonnées manquantes, à raison d'une requête par seconde.

---

## 10. Tests

```bash
docker compose exec web python manage.py test evenements
```

Sans Oracle : `DB_ENGINE=sqlite python manage.py test evenements`.

La recherche sémantique et le géocodage sont désactivés pendant les tests. Les tests qui en ont besoin les activent eux-mêmes avec un modèle factice, sauf `tests_semantique_criteres.py` qui utilise le vrai modèle s'il est présent.

---

## 11. Conventions de l'interface

- Tout le CSS du module se trouve dans `templates/evenements/_styles.html`, avec des classes `ev-` et des variables `--ev-`.
- Les icônes sont des SVG de `templates/partials/icon.html` : aucun emoji.
- Les filtres sont de simples liens : ils fonctionnent sans JavaScript et l'URL peut être partagée.
- Accessibilité : libellés sur tous les champs, `aria-current` et `aria-pressed` sur les filtres, cibles d'au moins 40 px, focus visible, mise en page adaptée en dessous de 900 px.

---

## 12. Recommandations « Pour vous » (IA-02)

**Profil d'intérêt.** Chaque événement compte une seule fois, avec son interaction la plus forte : présence pointée 1,0, favori 0,6, consultation 0,3. Une inscription sans présence ne compte pas. Le poids est multiplié par `0,5^(jours / 90)`. Les intérêts de la fiche profil pèsent 0,3 au total. Le profil est la moyenne pondérée des vecteurs de `EvenementEmbedding`.

**Scores, entre 0 et 1**

- Contenu : similarité cosinus entre le profil et l'événement.
- Collaboratif : pour chaque événement vécu X et chaque candidat Y, `poids × communs / √(présents X × inscrits Y) × communs / (communs + 2)`. Il faut au moins 2 personnes en commun. Le maximum est retenu.
- Popularité : `log(1 + inscrits)` ramené au maximum.
- **Score final = 0,6 × contenu + 0,3 × collaboratif + 0,1 × popularité.**

**Diversification.** `MMR = 0,7 × score − 0,3 × proximité avec les cartes déjà choisies`. La proximité vaut 0,5 × cosinus + 0,5 si la catégorie est identique.

**Démarrage à froid.** Sans activité, la sélection générale combine 0,4 popularité, 0,3 date proche et 0,3 places disponibles. Elle est affichée comme « Sélection générale ». Les intérêts de la fiche profil la personnalisent s'ils existent.

**Exclusions.** Événements passés, complets, annulés, brouillons, avec liste d'attente, ou pour lesquels la personne a déjà une ligne d'inscription, même annulée. Elles sont revérifiées en base à chaque affichage, même avec le cache.

**Cache.** Invalidé après un favori, une consultation, une inscription, une présence, une modification d'événement ou de fiche profil. Il est propre à chaque processus (LocMem).

**Sans modèle d'IA.** Une comparaison des mots (TF-IDF) prend le relais et les vecteurs manquants sont calculés en arrière-plan.

---

## 13. Suggestion de créneaux (IA-08)

**Historique.** Le taux de présence (présents / inscriptions confirmées) est calculé par jour, tranche horaire et catégorie, à l'heure de Tunis. Les événements annulés, non terminés ou sans aucun pointage sont ignorés.

**Estimation.** `(présents + 10 × taux de référence) / (inscrits + 10)`. Sans données pour la catégorie à ce moment, l'estimation utilise les autres catégories, puis la moyenne générale, avec la mention « Historique limité ». Sans aucun historique, aucun taux n'est affiché.

**Conflits.** Un créneau qui chevauche, même en partie, un événement au même lieu est exclu. Un événement en ligne n'occupe aucun lieu ; un événement hybride n'occupe que ses jours en présentiel. Un événement au public similaire réduit le score selon sa similarité et la durée commune.

**Score = 0,7 × présence estimée + 0,3 × (1 − pénalité).** Les trois propositions tombent à des dates différentes.

**Vérification finale.** Le conflit de lieu est contrôlé de nouveau à la publication, au rétablissement et dans l'administration Django.

**Limites.** Deux lieux sont identiques si leur nom l'est, sans tenir compte des majuscules, accents et espaces. Deux publications envoyées exactement au même instant peuvent encore se croiser.
