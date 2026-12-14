# Protocole de test — QPI → GTL labels (playlist recommendation)

Ce document décrit comment reproduire en local le test de bout en bout de la fonctionnalité
"QPI (Quiz de Préférences Initial) → filtrage par GTL labels" dans le pipeline
`generate_playlist_recommendations` (`recommendation_v2`). Le backend convertit les réponses
`LIVRES` et `MUSIQUES` en libellés GTL, groupés par réponse, et les transmet dans `qpi_answers` :

```json
{"isQpi": true, "qpiAnswers": {"MANGAS": ["Manga / Manhwa / Man Hua"], "METAL": ["Hard Rock / Heavy Metal"]}}
```

Un retrieval Vertex (tops `booking_release_trend_desc`) est lancé **par réponse**, pour qu'une
réponse populaire (ex. mangas) n'écrase pas les autres (ex. SF ou metal). Chaque offre est
ensuite taguée avec sa réponse (`qpi_answer`) et la diversification alterne des blocs d'au plus
3 offres par réponse (ex. 3 romances → 3 metal → 3 mangas → 3 romances…). Si aucune réponse n'a de libellé, la pipeline repasse sur le parcours
classique (cold start / algo, avec ranking).

Pour le socle commun (lancer les APIs, obtenir un utilisateur de test, s'authentifier,
Swagger...), voir [`backend_testing_guide.md`](./backend_testing_guide.md). Ce document ne
couvre que ce qui est spécifique au QPI.

## Pré-requis additionnels

En plus du socle commun décrit dans
[`backend_testing_guide.md`](./backend_testing_guide.md#1-pré-requis) : pour récupérer de
vraies offres, `recommendation_v2` doit être connectée à la DB distante
(`make start-with-remote-db` ou `make dev-with-streamlit`).

## 1. Tester via la page Streamlit (recommandé)

La page **Parcours QPI (local)** enchaîne vérification des prérequis, création de
l'utilisateur de test, connexion, QPI en tuiles (soumis via
`POST /native/v1/cultural_survey/answers`, comme l'app) et appel de la playlist
`isQpi: true`. Les réponses enregistrées en base (`user_cultural_survey`) sont visibles dans
la barre latérale. Voir
[`backend_testing_guide.md`](./backend_testing_guide.md#9-tester-le-parcours-qpi-depuis-lui-streamlit).

Pour couvrir les cas QPI, faire plusieurs passages en sélectionnant :

- plusieurs réponses `LIVRES` / `MUSIQUES` (ex. `ROMANS`, `METAL`) : alternance de blocs de 3 ;
- aucune réponse `LIVRES` / `MUSIQUES` : retour au parcours classique.

## 2. Tester manuellement (`curl`)

Obtenir un utilisateur et un access token comme décrit dans
[`backend_testing_guide.md`](./backend_testing_guide.md#3-obtenir-un-utilisateur-de-test),
puis enregistrer des réponses QPI et appeler la playlist :

```bash
TOKEN="<accessToken>"

curl -s -X POST "http://localhost:5001/native/v1/cultural_survey/answers" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"answers": [
        {"questionId": "LIVRES", "answerIds": ["ROMANS", "PHILOSOPHIE"]},
        {"questionId": "MUSIQUES", "answerIds": ["METAL", "RAP"]}
      ]}'

curl -s -X POST "http://localhost:5001/native/v1/recommendation/playlist" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"isQpi": true}' | python3 -m json.tool
```

### Vérifier les logs

- Côté `recommendation_v2` (terminal FastAPI) : chercher le log
  `"🧩 Sending one QPI retrieval payload per answer."` et vérifier que `qpi_answers` contient
  les libellés transmis par le backend, groupés par réponse.
- Il y a un payload Vertex par réponse, chacun avec le filtre `{"gtl_l2": {"$in": [...]}}`
  contenant uniquement les libellés de cette réponse.
- La pipeline QPI ignore le ranking Vertex : le log `"⏭️ Skipping Vertex AI ranking for QPI."`
  confirme cette étape, puis les offres alternent par blocs de 3 par réponse QPI
  (log `"🧩 QPI diversification applied."`).
- Si `isQpi` est vrai mais qu'aucune réponse n'a de libellé, `reco_origin` vaut `cold_start`
  ou `algo` au lieu de `qpi`.
