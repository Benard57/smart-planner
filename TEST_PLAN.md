Voici les 60 tests. Je les ai écrits pour qu'un agent de code puisse les exécuter sans interprétation : variables d'environnement partout, données de test préfixées `QA_` et regroupées dans un projet `__qa__`, pour un nettoyage fiable (T59).

## Conventions communes

```bash
BASE=http://100.100.220.99:8090
PUB=https://nickel-ronald-browsing-heart.trycloudflare.com
# Token chargé depuis le .env serveur, jamais affiché ni écrit dans un log ni un test
export API_TOKEN=$(grep '^API_TOKEN=' /home/benard/smart-planner-api/.env | cut -d= -f2-)
H="Authorization: Bearer $API_TOKEN"
```

- **Avant de commencer** : `cp data/tasks.db data/tasks.db.qa-bak`, copie de `config.json` et de `inbox_tasks.md`.
- **Automatisation** : 🤖 = 100 % automatisable (pytest/CLI), ◐ = automatisable puis contrôle visuel rapide, 👀 = manuel.
- **Tests destructifs** (T12, T25, T26, T31, T32) : à lancer en fin de session, car ils coupent des conteneurs.

## 1. API REST et CRUD (T01–T12)

| ID | Prérequis | Action / Commande | Résultat attendu |
|---|---|---|---|
| [x] T01 🤖 | API up | `curl -s -w "%{http_code}" $BASE/health` (sans token) | 200, corps JSON d'état « ok » |
| [x] T02 🤖 | Token valide | `curl -s -H "$H" $BASE/tasks` | 200, tableau JSON (éventuellement vide) |
| [x] T03 🤖 | Aucune tâche `__qa__` | `POST /tasks` `{"raw_text":"QA_t03","project":"__qa__"}` | 200/201, `id` généré, valeurs par défaut : `importance=normal`, `status=pending`, `completed=false`, `created_at` rempli |
| [x] T04 🤖 | — | `POST /tasks` avec **tous** les champs de `TaskInput` | Réponse identique à l'entrée, types respectés (dates ISO, booléens, entiers) |
| [x] T05 🤖 | T03 fait | `POST` avec `dedupe:true` du même texte avec casse, espaces et accents différents | Pas de seconde ligne ; la tâche existante est renvoyée ; `GET ?project=__qa__` donne 1 résultat |
| [x] T06 🤖 | — | `POST` du même texte sans `dedupe` | Comportement conforme à la spec (création ou rejet), cohérent et documenté |
| [x] T07 🤖 | T03 fait | `GET /tasks/{id}` existant puis inexistant | 200 puis 404 |
| [x] T08 🤖 | 6 tâches `__qa__` variées | `GET /tasks?project=__qa__&status=…&completed=…&priority=…`, seuls puis combinés | Résultats exacts pour chaque filtre et pour chaque combinaison |
| [x] T09 🤖 | T03 fait | `PATCH {"completed":true}` puis `PATCH` d'un id inexistant | Seuls les champs envoyés changent ; 404 pour l'inconnu |
| [x] T10 🤖 | Tâche créée | `DELETE /tasks/{id}` ×2, puis `GET` | 1er DELETE 200/204 ; re-GET 404 ; 2e DELETE 404 (ou idempotent, selon la spec) |
| [x] T11 🤖 | — | `POST` invalides : `importance:"urgent"`, `duration_minutes:-5`, `due_date:"nawak"`, `raw_text:""` | 422 à chaque fois, aucune ligne créée en base |
| [x] T12 🤖 | Fenêtre de maintenance | 20 `POST` parallèles (`xargs -P20`), puis `docker compose restart` | 20 tâches créées sans « database is locked », toujours présentes après redémarrage (WAL) |

## 2. Sécurité, Bearer et CORS (T13–T20)

| ID | Prérequis | Action / Commande | Résultat attendu |
|---|---|---|---|
| [x] T13 🤖 | — | GET, POST, PATCH, DELETE sur `/tasks` sans en-tête | 401 sur toutes les routes |
| [x] T14 🤖 | — | Token faux, vide, `Bearer` sans valeur, schéma `Basic` | 401 (jamais 500), aucun détail interne dans le message |
| [x] T15 🤖 | Code serveur accessible | `grep -rn "compare_digest" /home/benard/smart-planner-api` | Comparaison du token en temps constant (`hmac.compare_digest`) |
| [x] T16 🤖 | — | `GET /tasks?token=$API_TOKEN` sans en-tête | 401 (le token en query string est refusé) |
| [x] T17 🤖 | — | `curl -i -X OPTIONS $BASE/tasks -H "Origin: https://example.com" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: authorization,content-type"` | `access-control-allow-origin: *`, `authorization` autorisé, **pas** de `allow-credentials: true` |
| [x] T18 🤖 | Accès shell serveur | `stat -c "%a %U" .env` ; `git check-ignore .env` ; `docker run --rm --entrypoint ls <image> -la /app` | `600 benard` ; `.env` ignoré par Git ; `.env` absent de l'image Docker |
| [x] T19 🤖 | — | `raw_text:"'; DROP TABLE tasks;--"`, `GET ?project=' OR 1=1 --` | Texte stocké tel quel, filtre sans effet, table intacte |
| [x] T20 🤖 | — | `raw_text` de 1 Mo ; 500 requêtes à token invalide en rafale | 413/422 sur le gros payload, aucune trace de stack dans la réponse, API toujours répondante ensuite |

## 3. Cloudflare Tunnel HTTPS et réseau (T21–T26)

| ID | Prérequis | Action / Commande | Résultat attendu |
|---|---|---|---|
| [x] T21 🤖 | Tunnel actif | `curl -s -w "%{http_code} %{ssl_verify_result}" $PUB/health` | 200, certificat TLS valide (`0`) |
| [x] T22 🤖 | — | `GET $PUB/tasks` sans puis avec token ; comparer le JSON avec `$BASE/tasks` | 401 puis 200 ; contenu identique à l'accès direct |
| [ ] (MANUEL) T23 👀 | iPhone en 4G, Wi-Fi coupé, Tailscale désactivé | Requête `GET /health` vers `$PUB` depuis l'iPhone (Raccourcis ou navigateur) | Réponse 200 sans Tailscale |
| [x] T24 🤖 | — | 50 requêtes `GET /tasks` via `$PUB`, mesure du p95 (`curl -w "%{time_total}"`) | p95 inférieur au timeout client de 2,5 s ; sinon à signaler comme risque de fallback hors ligne |
| [x] T25 🤖 | Fenêtre de maintenance | `docker restart smartplanner-quick-tunnel`, relire l'URL dans les logs, appeler l'**ancienne** URL | Nouvelle URL générée (quick tunnel éphémère) ; l'ancienne ne répond plus ; le client affiche « Hors ligne » sans planter |
| [x] T26 🤖 | — | `ss -tlnp` ; `docker ps` ; tester `$PUB` sur les chemins d'autres services (`/api/v1`, `/signin`) ; lire les logs de `bold_allen` | Seul le port 8090 est exposé via le tunnel ; n8n, Gitea, Syncthing et AdGuard ne sont pas joignables ; `bold_allen` n'expose aucune route |

## 4. Intégration n8n → Obsidian + SQLite (T27–T34)

| ID | Prérequis | Action / Commande | Résultat attendu |
|---|---|---|---|
| [x] T27 🤖 | Workflow `Smart-Planner` actif | `POST /webhook/smart-planner-task` avec `{"text":"QA_t27"}` | 200 ; exécution visible dans n8n en succès |
| [x] T28 🤖 | — | Dictée standard `QA_t28` | Ligne ajoutée à `inbox_tasks.md` (format et horodatage attendus) **et** tâche créée dans SQLite |
| [x] T29 🤖 | — | Texte avec accents, emoji, guillemets, retour à la ligne, `- [ ]` Markdown | Fichier en UTF-8 correct, SQLite identique, structure du fichier non cassée |
| [x] T30 🤖 | — | Même dictée envoyée 2 fois | Comportement conforme à la spec : 2 lignes dans l'inbox mais 1 seule tâche SQLite (anti-doublon) |
| [x] T31 🤖 | Fenêtre de maintenance | `docker stop smartplanner-api`, envoyer une dictée, relancer l'API | Webhook en 200, ligne écrite dans l'inbox, nœud en erreur ignorée (`continueRegularOutput`), aucune perte |
| [x] T32 🤖 | Proxy lent ou `tc netem` | API ralentie à plus de 5 s, envoi d'une dictée | n8n coupe à 5 s et continue, inbox à jour. **Vérifier aussi** : la tâche manquante est-elle rattrapée plus tard ? Probablement pas (pas de retry), ce qui est à documenter comme limite connue |
| [x] T33 🤖 | Export du workflow | `grep -c "$API_TOKEN"` sur le JSON exporté ; changer le credential avec un mauvais token | Token absent du JSON (credential n8n) ; avec un mauvais token, erreur 401 gérée sans perte de l'inbox |
| [ ] (PARTIEL — serveur OK 10/10, pull Windows Syncthing bloqué OS/AV sur Documents\brain) T34 ◐ | Syncthing actif | 10 webhooks parallèles ; vérifier l'inbox et SQLite ; 👀 vérifier l'arrivée sur le PC | 10 lignes intactes (pas d'entrelacement), 10 tâches en base, fichier propagé en moins d'une minute, aucun `.sync-conflict` |

## 5. Client desktop : `bridge.py` et `tasks_api_client.py` (T35–T46)

Pour ces tests, l'agent démarre un faux serveur HTTP local (`http.server` dans un thread) afin de contrôler délais et erreurs.

| ID | Prérequis | Action / Commande | Résultat attendu |
|---|---|---|---|
| [x] T35 🤖 | Env Python | `pytest -q tests/` | 16 passed (base de non-régression) |
| [x] T36 🤖 | Faux serveur | `check_health` vers serveur OK, serveur lent (3 s), DNS invalide | True ; False ; False. Jamais d'exception, durée bornée à environ 2,5 s |
| [x] T37 🤖 | Faux serveur | `list_tasks`, `create_task`, `patch_task`, `delete_task` | En-tête `Authorization: Bearer` présent, JSON correct, timeout de 2,5 s respecté |
| [x] T38 🤖 | Faux serveur répondant 401 | `check_tasks_api_status(base_url, token)` | Statut « Token invalide », distinct de « Hors ligne » |
| [x] T39 🤖 | API injoignable, `config.json` rempli | `get_initial_state(fast_boot=False)` | Tâches chargées depuis le cache local, aucune erreur, démarrage non bloqué |
| [x] T40 🤖 | Local et distant différents | `merge_remote_tasks` : nouveau distant ; local seul ; même `id` en conflit | Nouveaux ajoutés ; local seul conservé et poussé ; conflit résolu selon la règle choisie (ex. dernière modification), sans doublon. **À préciser** : une tâche absente du serveur est-elle supprimée ou jamais poussée ? |
| [x] T41 🤖 | — | Tâche locale sans id serveur, même titre normalisé qu'une tâche distante | Fusionnées, une seule ligne résultante |
| [x] T42 🤖 | Faux serveur qui compte les appels | `sync_diff` sans modification, puis avec 1 ajout, 1 modif, 1 suppression | 0 appel ; puis exactement 1 POST, 1 PATCH, 1 DELETE |
| [x] T43 🤖 | — | `save_todo_tasks` : ajout, modif, suppression, puis coupure réseau en cours de route | Serveur à jour dans le cas normal ; en cas de coupure, `config.json` sauvegardé, aucune exception côté UI, rattrapage au démarrage suivant |
| [x] T44 🤖 | — | `complete_placed_task` en ligne puis hors ligne | En ligne : `done` local + PATCH `completed=true`. Hors ligne : local fait, synchronisé ensuite |
| [x] T45 🤖 | — | `promote_idea_to_task` | Un seul POST, champs corrects, `id` identique en local et sur le serveur |
| [x] T46 🤖 | Faux serveur capricieux | Réponses 500 aléatoires, délais de 3 s, JSON invalide, `DELETE` renvoyant 404 | Aucun plantage ; `config.json` toujours un JSON valide (écriture atomique) ; un 404 sur `DELETE` est traité comme un succès |

## 6. UI Réglages et UX (T47–T52)

Automatisation possible avec Playwright sur `index.html` et un `bridge` simulé (pywebview s'y prête mal), puis contrôle visuel dans l'application réelle.

| ID | Prérequis | Action / Commande | Résultat attendu |
|---|---|---|---|
| [x] T47 ◐ | App lancée | Ouvrir Réglages | Carte « Synchronisation des tâches » présente, champ token de type `password`, bouton « Tester & synchroniser » |
| [x] T48 ◐ | URL et token valides | Cliquer sur « Tester & synchroniser » avec l'URL Tailscale, puis avec `$PUB` | Badge « API connectée ✓ » dans les deux cas |
| [x] T49 ◐ | — | Mauvais token ; URL fausse ; API coupée | « Token invalide » ; « Hors ligne » ; UI non gelée (indicateur de chargement, retour en 3 s environ) |
| [x] T50 🤖 | Repo | `grep -n "API_TOKEN" index.html` | Plus de backticks Markdown autour de `API_TOKEN` dans le label |
| [x] T51 ◐ | — | Saisir `  http://host:8090/ ` (espaces, slash final, sans schéma), enregistrer, redémarrer l'app | URL normalisée ; valeurs conservées ; token jamais écrit dans les logs ni la console |
| [ ] (MANUEL) T52 👀 | App avec tâches distantes | Après synchronisation, regarder la liste ; redimensionner la fenêtre | Tâches distantes visibles sans redémarrage, accents corrects, mise en page lisible en petite fenêtre |

## 7. Build .exe, hygiène Git et nettoyage (T53–T60)

| ID | Prérequis | Action / Commande | Résultat attendu |
|---|---|---|---|
| [x] T53 🤖 | PyInstaller installé | Lancer la commande de build du projet | Code retour 0, `.exe` présent dans `dist/` |
| [x] T54 ◐ | `.exe` construit | Lancer l'exe, attendre 10 s, tester le processus | Processus toujours actif, fenêtre affichée, aucune trace d'erreur |
| [ ] (MANUEL) T55 👀 | Windows Sandbox ou PC sans Python | Lancer l'exe, ouvrir Réglages, tester la sync | Fonctionne sans Python installé, assets web (HTML/JS) bien embarqués |
| [x] T56 🤖 | Repo local | `gitleaks detect` ; `git log -p -S"$API_TOKEN" --all` | Aucune fuite, y compris dans l'historique |
| [x] T57 🤖 | — | Vérifier `AppConfig` par défaut ; `grep -rl "$API_TOKEN" dist/` ; `git check-ignore config.json` | `tasks_api_url` et `tasks_api_token` vides par défaut ; token absent du build ; `config.json` utilisateur non suivi |
| [x] T58 🤖 | Accès serveur | `git -C /home/benard/homelab ls-files`, recherche du token dans Gitea et dans la branche `homelab-backup` de GitHub | `.env` de `smart-planner-api` absent de tous les dépôts ; token introuvable |
| [x] T59 🤖 | Tests terminés | Supprimer toutes les tâches `__qa__` (API), retirer les lignes `QA_` de `inbox_tasks.md`, restaurer `config.json` | `GET /tasks?project=__qa__` renvoie `[]` ; nombre total de tâches identique à l'état initial |
| [x] T60 🤖 | T01–T59 terminés | `pytest --junitxml=report.xml` ; comparer `sqlite3 tasks.db .dump` avant/après (hors `__qa__`) | Code retour 0, rapport JUnit généré, base identique à l'état initial |

## Répartition de l'automatisation

- **100 % automatisables** : 49 tests (T01–T22, T24–T33, T35–T46, T50, T53, T56–T60).
- **Automatisables avec contrôle visuel rapide** : T34, T47–T49, T51, T54.
- **Manuels** : T23 (4G sur iPhone), T52 (rendu visuel), T55 (machine Windows propre).

## Trois risques que ces tests devraient révéler

1. **Quick Tunnel éphémère** : l'URL `trycloudflare.com` change à chaque redémarrage du conteneur et n'a aucune garantie de disponibilité (T25). Pour un usage durable, un tunnel nommé avec un domaine est plus fiable. Ton conteneur `bold_allen` en est probablement le début.
2. **Pas de rattrapage dans n8n** : avec `onError: continueRegularOutput`, une dictée perdue côté API n'est jamais renvoyée (T32). Un petit script qui compare `inbox_tasks.md` à SQLite réglerait ça.
3. **Règle de suppression ambiguë à la fusion** : une tâche présente en local mais absente du serveur peut être soit « jamais poussée », soit « supprimée ailleurs » (T40). Un champ `deleted_at` (suppression logique) rend la synchro nettement plus sûre.

Si tu veux, je peux t'écrire le squelette pytest (`tests/qa/`) avec le faux serveur HTTP et les fixtures de nettoyage pour que Antigravity n'ait plus qu'à compléter les cas.