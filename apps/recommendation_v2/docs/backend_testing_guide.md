# Guide — Tester une fonctionnalité backend en local (pass-culture-main ↔ recommendation_v2)

Ce document décrit le socle commun pour tester n'importe quelle route backend en local :
lancer les APIs, obtenir un utilisateur de test, s'authentifier, puis appeler une route
protégée (via `curl` ou via Swagger).

Pour un protocole spécifique à la fonctionnalité QPI → GTL labels, voir
[`qpi_gtl_labels_test_protocol.md`](./qpi_gtl_labels_test_protocol.md).

## 1. Pré-requis

- `pass-culture-main/api` démarré en local (Flask), port `5001`.
- `api-data/apps/recommendation_v2` démarré en local (FastAPI), port `8801`.
- Connexion DB applicative locale opérationnelle (`pass-culture-main/api`, `DATABASE_URL` de
  `.env.local.secret` : PostgreSQL natif, ex. `localhost:5432`, ou Docker, ports 5434/5433).
- Pour que `pcapi` appelle l'API de reco locale, dans `pass-culture-main/api/.env.local.secret`
  (puis redémarrer `pcapi`) :

  ```bash
  RECOMMENDATION_BACKEND=pcapi.connectors.recommendation.HttpBackend
  RECOMMENDATION_API_AUTHENTICATION_TOKEN=local  # optionnel : non vérifié par l'API de reco en local
  RECOMMENDATION_API_URL=http://localhost:8801
  ENABLE_EMAIL_CONFIRMATION_BYPASS=1
  ```

## 2. Lancer les APIs

**pass-culture-main/api** (Flask) :

```bash
cd pass-culture-main/api
source .venv/bin/activate
command python src/pcapi/app.py
```

**api-data/apps/recommendation_v2** (FastAPI) :

```bash
cd api-data/apps/recommendation_v2
make start
```

Pour pointer `recommendation_v2` sur la base de données distante (staging) via tunnel SSH :

```bash
make start-with-remote-db
```

> 💡 La page Streamlit **Parcours QPI (local)** (voir [section 9](#9-tester-le-parcours-qpi-depuis-lui-streamlit))
> propose aussi un bouton pour démarrer/arrêter `pcapi` directement depuis l'UI — pratique
> si vous ne voulez pas garder un terminal dédié ouvert. PostgreSQL/Redis doivent cependant
> déjà tourner (voir prérequis ci-dessus).

## 3. Obtenir un utilisateur de test

### a. Utilisateur déjà seedé (réutilisable tant que la DB locale n'est pas réinitialisée)

| Email | Password | User ID |
|---|---|---|
| `qpi_test4@example.com` | `user@AZERTY123` | `7` |

Si la DB a été réinitialisée (ou si un autre utilisateur teste en parallèle et a besoin de
le re-créer), le recréer avec le même email/ID via `flask shell` :

```bash
cd pass-culture-main/api
source .venv/bin/activate
command flask shell <<'EOF'
from pcapi.core.users.factories import BeneficiaryGrant18Factory
from pcapi.core.users.models import User
from pcapi.models import db

user = db.session.query(User).filter_by(email="qpi_test4@example.com").one_or_none()
if not user:
    user = BeneficiaryGrant18Factory(email="qpi_test4@example.com")

print("USER_ID:", user.id, "EMAIL:", user.email)
exit()
EOF
```

Le mot de passe par défaut des factories de test est `settings.TEST_DEFAULT_PASSWORD`
(actuellement `user@AZERTY123`).

### b. Seeder un nouvel utilisateur à la volée

```bash
cd pass-culture-main/api
source .venv/bin/activate
command flask shell <<'EOF'
from pcapi.core.users.factories import BeneficiaryGrant18Factory

user = BeneficiaryGrant18Factory(email="mon_test@example.com")

print("USER_ID:", user.id, "EMAIL:", user.email)
exit()
EOF
```

## 4. Obtenir un access token JWT

```bash
curl -s -X POST http://localhost:5001/native/v1/signin \
  -H "Content-Type: application/json" \
  -d '{"identifier": "qpi_test4@example.com", "password": "user@AZERTY123"}' \
  | python3 -m json.tool
```

Récupérer le champ `accessToken` de la réponse (durée de vie courte, ~15 min — regénérer
si une requête échoue avec un 401).

## 5. S'authentifier sur une route protégée

Pattern générique à réutiliser pour n'importe quelle route :

```bash
TOKEN="<accessToken obtenu à l'étape 4>"

curl -s -X POST "http://localhost:5001/native/v1/<route>" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"...": "..."}' | python3 -m json.tool
```

## 6. Exemples — routes de recommandation (`pass-culture-main`)

### `GET /native/v1/recommendation/similar_offers/{offer_id}`

Route non protégée : l'authentification est optionnelle (un utilisateur connecté affine la
recommandation, mais un appel anonyme fonctionne aussi).

```bash
curl -s "http://localhost:5001/native/v1/recommendation/similar_offers/12345" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

### `POST /native/v1/recommendation/playlist`

Route protégée (`@authenticated_and_active_user_required`) :

```bash
curl -s -X POST "http://localhost:5001/native/v1/recommendation/playlist" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"isQpi": false}' | python3 -m json.tool
```

## 7. Appeler les routes depuis le Swagger de pass-culture-main

Toutes les routes `/native/v1/*` sont aussi testables depuis l'UI Swagger générée par
`pass-culture-main/api`, sans passer par `curl` :

👉 [http://localhost:5001/native/apidoc/swagger](http://localhost:5001/native/apidoc/swagger)

1. Cliquer sur **Authorize**, entrer `Bearer <accessToken>` (token obtenu à l'étape 4).
2. Chercher la route voulue (ex. `POST /native/v1/recommendation/playlist`).
3. Cliquer sur **Try it out**, renseigner le body JSON, puis **Execute**.

## 8. Vérifier les logs

- Côté `pass-culture-main/api` (terminal Flask) : les logs applicatifs (requêtes entrantes,
  erreurs, logs métier ajoutés dans le code).
- Côté `recommendation_v2` (terminal FastAPI) : les logs de résolution des recommandations.

## 9. Tester le parcours QPI depuis l'UI Streamlit

Une page Streamlit dédiée, **Parcours QPI (local)** (`streamlit/pages/QPI_Workflow.py`),
guide pas à pas le test du parcours QPI → playlist de recommandation, sans `curl` ni
`flask shell`. Chaque étape n'est débloquée que si la précédente a réussi, et les choix sont
volontairement contraints pour éviter les erreurs (pas d'appel de route arbitraire) :

0. **Prérequis** : emplacement du repo `pass-culture-main` (champ **Chemin du repo
   pass-culture-main** + **💾 Enregistrer**, sauvegardé dans
   `streamlit/.qpi_workflow_settings.json`, gitignoré). À défaut, la page utilise la variable
   d'env `PASS_CULTURE_MAIN_DIR`, puis un dossier `pass-culture-main` voisin d'`api-data`.
   Changer de repo relance tout le parcours. Puis statut de l'API `pcapi` (ping `GET /health/api`), de Redis (obligatoire pour
   le signin), de PostgreSQL (obligatoire pour créer l'utilisateur) et de l'API de
   recommandation locale (`GET /`), avec un bouton **🔄 Revérifier**. Les URLs
   (`DATABASE_URL`, `REDIS_URL`, `RECOMMENDATION_API_URL`) sont lues comme le fait pcapi :
   `pass-culture-main/api/.env.development` surchargé par `.env.local.secret`. Cela marche
   donc avec un PostgreSQL natif (ex. `localhost:5432`) comme avec celui de Docker. La page
   vérifie aussi que pcapi est configuré pour appeler l'API de reco locale (voir ci-dessous).
   Un bouton **🚀 Démarrer pcapi** / **🛑 Arrêter pcapi** lance/arrête
   `python src/pcapi/app.py` en arrière-plan (PostgreSQL/Redis ne sont pas gérés par la page).
1. **Utilisateur de test** (automatique) : un seul utilisateur en dur,
   `test-qpi+e2e@example.com`, avec le mot de passe par défaut des factories
   (`user@AZERTY123`, `settings.TEST_DEFAULT_PASSWORD`). Rien à saisir : s'il existe, il est
   réutilisé, sinon il est créé via `flask shell` (`BeneficiaryGrant18Factory`).
2. **Connexion** (automatique) : signin avec cet utilisateur. Le bouton **🔄 Se reconnecter**
   rafraîchit le token JWT (~15 min) sans perdre la progression du QPI. En cas de 401, la
   reconnexion se fait automatiquement.
3. **Questionnaire QPI** : les questions de `GET /native/v1/cultural_survey/questions` sont
   affichées une par une sous forme de tuiles à sélectionner (Précédent / Passer / Suivant).
   Les sous-questions (ex. `FESTIVALS`) n'apparaissent que si la réponse parente est
   sélectionnée, comme dans l'app. Après la dernière question, les réponses sont soumises
   automatiquement à `POST /native/v1/cultural_survey/answers`.
4. **Playlist de recommandation** : `POST /native/v1/recommendation/playlist` avec
   `{"isQpi": true}` (+ géolocalisation de la barre latérale), affichée sous forme de cartes.

La barre latérale permet aussi d'afficher les réponses QPI enregistrées en base pour
l'utilisateur de test (table `user_cultural_survey`).

Lancer l'UI depuis `api-data/apps/recommendation_v2` :

```bash
cd api-data/apps/recommendation_v2
make streamlit
```

Puis ouvrir l'URL affichée dans le terminal (par défaut
[http://localhost:8501](http://localhost:8501)) et sélectionner la page **Parcours QPI
(local)** dans la barre latérale (section "Outils locaux"). L'UI cible toujours
`http://localhost:5001` (le `pcapi` local démarré à l'étape 2).

Pour lancer l'API `recommendation_v2` et l'UI Streamlit en une seule commande (avec tunnel
SSH vers la DB distante) :

```bash
make dev-with-streamlit
```

## Pour aller plus loin

Protocole de test spécifique à la fonctionnalité QPI (Quiz de Préférences Initial) → GTL
labels, incluant le seed de réponses QPI réalistes et la vérification de la résolution GTL :
voir [`qpi_gtl_labels_test_protocol.md`](./qpi_gtl_labels_test_protocol.md).
