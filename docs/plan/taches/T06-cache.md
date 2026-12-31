# T06 · Cache et exécution unique

## But
Une deuxième ouverture répond en moins d'une seconde sans relire l'entrepôt, une donnée changée se voit en 60 s, et plusieurs ouvertures simultanées ne lancent chaque requête qu'une fois (D12, D13).

## Contexte
- Design D5, D15, V8, V10 dans `tdb-decisions.md`. `HORS/recherche/existant.md` : X13, X17, section 2.7, et la note de la section 2.14 sur le retard des compteurs.
- T04 fournit `engine.read`, seule entrée du moteur. T07 l'appelle déjà : sa signature ne change pas. T03 remplit les tables lues de `tdb_queries`.
- Verrou à imiter : `web/slack_ask.py` (`SET NX EX`, jeton). Client : `web/redis_conn.py`, délai de socket de 5 s.

## Périmètre
- `web/tdb/cache.py`, appelé dans `web/tdb/engine.py` après la vérification de la signature et des filtres, jamais avant.
- La requête qui donne les valeurs d'un filtre `code` passe elle aussi par le cache et l'exécution unique, sinon chaque lecture en cache toucherait l'entrepôt.
- Version d'une table : OID et `n_tup_ins + n_tup_upd + n_tup_del`, lus dans `pg_class` et `pg_stat_user_tables` pour les tables de `tdb_queries`. Une vue compte par son seul OID, ses tables sont listées à côté (T03).
- Les versions sont gardées 50 s dans Redis, pour tenir les 60 s avec le retard des compteurs. Elles se lisent avant la requête, jamais après. Lecture des versions en échec : comme un 503, dernière bonne réponse si elle existe.
- Clé : empreinte de slug, sha, requête, filtres convertis, `scope`, `:today`, versions des tables. Aucune valeur de filtre en clair dans le nom de la clé.
- Réponse gardée 24 h, 1 Mo au plus. Aucune erreur n'est gardée. Lecture en cache : `cached` vrai, `read_at` d'origine, ligne `tdb_runs` marquée en cache.
- Table sans version, ou liste de tables vide : lecture directe, rien n'est gardé, `logger.warning` avec le slug et la requête.
- Plafond : aucune écriture quand `used_memory` de Redis dépasse 128 Mo. Toutes les clés `tdb:*` ont une durée de vie. Ne jamais changer la politique d'éviction.
- Exécution unique : verrou Redis par clé, avec jeton, expiration de 40 s, rendu par son seul détenteur. Les autres relisent la réponse toutes les 100 ms, sans occuper de thread, dans la limite de 28 s de T04, puis 503. Si le détenteur échoue, un seul des suivants reprend le verrou.
- Dernière bonne réponse : une clé par slug, sha, requête, filtres et `scope`, sans les versions ni `:today`, désigne la dernière réponse gardée. Elle est servie quand l'entrepôt rend 503 ou 504, avec son ancien `read_at`. Elle ne l'est jamais après 400, 403, 404, 409 ou 422.
- Redis absent ou muet : lecture directe et `logger.warning`, le TDB répond. Après une première erreur Redis, plus aucun appel Redis dans la même lecture : chacun coûterait 5 s.
- Hors périmètre : second Redis (après le POC), relance de l'export (T15), durée de vie propre à Notion (T17), mesures sur le vrai entrepôt (T11).

## Vérification
```bash
make lint
make test
uv run --frozen pytest tests/test_tdb_cache.py
uv run --frozen pytest -m integration tests/test_tdb_cache_warehouse.py tests/test_tdb_two_processes.py
for i in 1 2 3 4 5; do uv run --frozen pytest -m integration tests/test_tdb_two_processes.py || exit 1; done
```
Les deux fichiers d'intégration ont besoin du Postgres et du Redis de la tâche. Les tables sont écrites et validées pour de vrai, et le test attend le compteur.
- `test_tdb_two_processes.py` : deux processus Python distincts, 10 ouvertures simultanées à froid, 5 par processus. Chaque ouverture lit deux requêtes d'une seconde, enregistrées et signées par le test. Attendu : 10 ouvertures réussies, une seule ligne `tdb_runs` hors cache par requête, 3 connexions au plus par processus, et `run_in_thread` répond en moins d'une seconde pendant l'essai.
- Preuve négative 1 : retirer le verrou, ce test compte plusieurs exécutions et devient rouge ; le remettre.
- Preuve négative 2 : retirer `scope` de la clé, un test à deux périmètres devient rouge ; le remettre.
- Fraîcheur : ajouter une ligne, puis recréer la table et la renommer. Après expiration des versions, la nouvelle réponse sort. Le test raccourcit la durée de garde et vérifie à part qu'elle vaut 50 s.
- Filtre à liste par requête : la deuxième lecture ne laisse aucune ligne hors cache.
- Les tests unitaires prennent `fakeredis`, déjà installé.
- Autres cas : vue dont la table change, changement de jour, Redis arrêté, plafond atteint, erreur jamais gardée, dernière bonne réponse.

## Fini quand
- Le test à 2 processus et 10 ouvertures passe 5 fois de suite.
- La deuxième lecture de `tdb/demo` prend moins d'une seconde et ne lance aucune requête métier, prouvé par `tdb_runs`.
- La signature de `engine.read` est inchangée.
- Repli : si le test à 2 processus reste instable après 3 corrections, le rapport donne les comptes obtenus et la tâche n'est pas déclarée finie.
