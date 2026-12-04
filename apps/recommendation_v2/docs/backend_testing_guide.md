# Guide — Tester une fonctionnalité backend en local (pass-culture-main ↔ recommendation_v2)

Ce document décrit le socle commun pour tester n'importe quelle route backend en local :
lancer les APIs, obtenir un utilisateur de test, s'authentifier, puis appeler une route
protégée (via `curl` ou via Swagger).

Pour un protocole spécifique à la fonctionnalité QPI → GTL labels, voir
[`qpi_gtl_labels_test_protocol.md`](./qpi_gtl_labels_test_protocol.md).

## 1. Pré-requis

- `pass-culture-main/api` démarré en local (Flask), port `5001`.
- `api-data/apps/recommendation_v2` démarré en local (FastAPI), port `8801`.
- Connexion DB applicative locale opérationnelle (`pass-culture-main/api`, ports 5434/5433).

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

> 💡 La page Streamlit **Backend Local Tests** (voir [section 9](#9-tester-depuis-lui-streamlit-sans-curl-ni-swagger))
> propose aussi un bouton pour démarrer/arrêter `pcapi` directement depuis l'UI, en
> plus d'appeler ses routes — pratique si vous ne voulez pas garder un terminal dédié
> ouvert. PostgreSQL/Redis doivent cependant déjà tourner (voir prérequis ci-dessus).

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

## 9. Tester depuis l'UI Streamlit (sans curl ni Swagger)

Une page Streamlit dédiée (`streamlit/pages/Backend_Local_Tests.py`) permet de faire les
étapes 2 à 6 (démarrer/arrêter `pcapi`, s'authentifier, puis appeler une route
`/native/v1/...`) sans taper de `curl` :

0. **Statut + démarrage de `pcapi`** : indicateur vert/orange (ping `GET /health/api`), et un
   bouton **🚀 Démarrer pcapi** / **🛑 Arrêter pcapi** qui lance/arrête
   `python src/pcapi/app.py` en arrière-plan (nécessite que PostgreSQL/Redis tournent déjà,
   voir étape 1 — non géré par ce bouton). Si le bouton n'est pas disponible (venv introuvable
   sur la machine), un rappel des commandes manuelles est affiché.
1. **Connexion (signin)** pour obtenir un JWT.
2. **Appel générique** d'une route avec query params / body JSON et des préréglages prêts à
   l'emploi (questions QPI, soumission de réponses QPI, playlist `isQpi: true`/`false`, offres
   similaires...).

Lancer l'UI depuis `api-data/apps/recommendation_v2` :

```bash
cd api-data/apps/recommendation_v2
make streamlit
```

Puis ouvrir l'URL affichée dans le terminal (par défaut
[http://localhost:8501](http://localhost:8501)) et sélectionner la page **Backend Local
Tests** dans la barre latérale. Par défaut, l'UI cible `http://localhost:5001` (le `pcapi`
local démarré à l'étape 2) — modifiable dans le champ "URL de base de pcapi" en haut de la
page.

Pour lancer l'API `recommendation_v2` et l'UI Streamlit en une seule commande (avec tunnel
SSH vers la DB distante) :

```bash
make dev-with-streamlit
```

## Pour aller plus loin

Protocole de test spécifique à la fonctionnalité QPI (Quiz de Préférences Initial) → GTL
labels, incluant le seed de réponses QPI réalistes et la vérification de la résolution GTL :
voir [`qpi_gtl_labels_test_protocol.md`](./qpi_gtl_labels_test_protocol.md).
