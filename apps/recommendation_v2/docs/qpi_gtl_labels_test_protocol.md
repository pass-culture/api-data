# Protocole de test — QPI → GTL labels (playlist recommendation)

Ce document décrit comment reproduire en local le test de bout en bout de la fonctionnalité
"QPI (Quiz de Préférences Initial) → résolution des GTL labels" dans le pipeline
`generate_playlist_recommendations` (`recommendation_v2`).

Pour le socle commun (lancer les APIs, obtenir un utilisateur de test, s'authentifier,
Swagger...), voir [`backend_testing_guide.md`](./backend_testing_guide.md). Ce document ne
couvre que ce qui est spécifique au QPI.

## Pré-requis additionnels

En plus du socle commun décrit dans
[`backend_testing_guide.md`](./backend_testing_guide.md#1-pré-requis) :

- Connexion DB recommendation_v2 (remote/staging via tunnel SSH, port 3307) si vous voulez
  tester l'appel HTTP complet (voir `RECOMMENDATION_API_URL` dans
  `pass-culture-main/api/.env.local.secret`).

## 1. Seeder un utilisateur de test avec des réponses QPI réelles

```bash
cd pass-culture-main/api
source .venv/bin/activate
command flask shell <<'EOF'
from pcapi.core.users.factories import BeneficiaryGrant18Factory
from pcapi.core.cultural_survey.factories import UserCulturalSurveyFactory
from pcapi.core.cultural_survey.cultural_survey import SURVEY_QUESTIONS_AND_ANSWERS
from random import randrange
from factory.fuzzy import FuzzyChoice

user = BeneficiaryGrant18Factory(email="qpi_test4@example.com")

# Force au moins 1 réponse par question (évite des MUSIQUES/LIVRES vides)
answers = []
for question, possible_answers in SURVEY_QUESTIONS_AND_ANSWERS:
    n = randrange(len(possible_answers)) or 1
    answers.append({
        "question_id": question.id.value,
        "answer_ids": [FuzzyChoice(possible_answers).fuzz().id.value for _ in range(n)],
    })

survey = UserCulturalSurveyFactory(user=user, answers=answers)

print("USER_ID:", user.id, "EMAIL:", user.email)
for a in survey.answers:
    print(a)
exit()
EOF
```

**Utilisateur de test déjà seedé localement avec des réponses QPI (reproductible tant que la
DB locale n'est pas réinitialisée) :**

| Email | Password | User ID |
|---|---|---|
| `qpi_test4@example.com` | `user@AZERTY123` | `7` |

Réponses actuellement seedées pour cet utilisateur (basées sur un enregistrement réel) :

```text
{'answer_ids': ['PHILOSOPHIE', 'SOCIETE', 'ROMANS'], 'question_id': 'LIVRES'}
{'answer_ids': ['METAL', 'FILMS', 'CLASSIQUE', 'RAP'], 'question_id': 'MUSIQUES'}
```

Si la DB a été réinitialisée, se référer à
[`backend_testing_guide.md`](./backend_testing_guide.md#3-obtenir-un-utilisateur-de-test) pour
recréer l'utilisateur, puis relancer le script ci-dessus pour lui associer des réponses QPI.

### Vérifier les surveys existants / filtrer sur MUSIQUES-LIVRES

```bash
cd pass-culture-main/api
source .venv/bin/activate
command flask shell <<'EOF'
from pcapi.core.cultural_survey.models import UserCulturalSurvey
from pcapi.models import db

rows = db.session.query(UserCulturalSurvey).all()
print(f"TOTAL_SURVEYS: {len(rows)}")
for row in rows:
    matching = [a for a in row.answers if a.get("question_id") in ("MUSIQUES", "LIVRES")]
    print(f"user_id={row.userId} matching_count={len(matching)} matching={matching}")
exit()
EOF
```

## 2. Tester l'endpoint playlist avec `isQpi: true`

Obtenir un access token JWT comme décrit dans
[`backend_testing_guide.md`](./backend_testing_guide.md#4-obtenir-un-access-token-jwt), puis :

```bash
TOKEN="<accessToken obtenu à l'étape précédente>"

curl -s -X POST "http://localhost:5001/native/v1/recommendation/playlist" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"isQpi": true}' | python3 -m json.tool
```

Vous pouvez aussi passer par le Swagger de pass-culture-main — voir
[`backend_testing_guide.md`](./backend_testing_guide.md#7-appeler-les-routes-depuis-le-swagger-de-pass-culture-main),
ou par l'UI Streamlit — voir
[`backend_testing_guide.md`](./backend_testing_guide.md#9-tester-depuis-lui-streamlit-sans-curl-ni-swagger)
(préréglage "Playlist recommandation — isQpi=true").

### Vérifier les logs

- Côté `recommendation_v2` (terminal FastAPI) : chercher le log
  `"🧩 QPI context resolved into Titelive GTL labels."` → doit contenir :
  - `qpi_record` : la liste brute des réponses QPI envoyées par le client.
  - `backend_names` : uniquement les `answer_ids` des questions `MUSIQUES`/`LIVRES`,
    aplatis en une liste de strings (pas de liste de listes).
  - `gtl_labels` : les labels GTL Titelive résolus (non vide si `backend_names` contient
    des valeurs connues dans `qpi_gtl_mapping_mv`).


