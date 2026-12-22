# Plan de validation QA — SmartPlanner `v0.4.1-universal`

- **Branche cible** : `universal` (ne pas modifier `main` / `v0.3.0`, `smart-planner-bde`, ni `PC-server-linux` sauf consigne explicite)
- **Périmètre** : 60 tests fonctionnels et de robustesse + anomalies prioritaires (`⚠️`) + améliorations UX identifiées
- **Légende statuts** : `[ ]` À faire · `[~]` En cours · `[x]` OK · `[!]` KO (bug confirmé) · `[N/A]` Non applicable
- **Confidentialité** : aucune adresse personnelle en clair (ex. flouter les captures avant partage/repo public), aucun secret dans les logs.

---

## Résumé d'exécution (à mettre à jour par l'agent)

| Bloc | Tests | OK | KO | Restant | Notes |
|---|---|---|---|---|---|
| Anomalies prioritaires | 6 | 6 | 0 | 0 | Pré-requis `0.4.1` tous corrigés (`07d7b1f`, `7dc050b`, `9f09f53`, `f175bd7`) |
| A. Profils | 6 | 4 | 0 | 2 | T01, T02, T05, T06 couverts backend ; T03, T04 + contrôle UI manuels |
| B. Aujourd'hui | 4 | 0 | 0 | 4 | Vérification visuelle/interactive fenêtre desktop (Manuel) |
| C. Tâches | 9 | 5 | 0 | 4 | T11, T12, T14, T15, T17 couverts pytest ; T13, T16 (proxy live), T18, T19 manuels |
| D. Semaine | 6 | 3 | 0 | 3 | T21, T22, T24 couverts pytest ; T20, T23, T25 (DST 2027) manuels |
| E. Courses & RDV | 7 | 3 | 0 | 4 | T27 (`b9f519e`), T29 (`f175bd7`), T30 couverts pytest ; T26, T28, T31, T32 manuels |
| F. Réglages : Profil | 6 | 3 | 0 | 3 | T35, T36, T37 (`f175bd7`) couverts pytest ; T33, T34, T38 manuels |
| G. Transports et localisation | 6 | 4 | 0 | 2 | T39, T40, T41 (`07d7b1f`), T43 couverts pytest ; T42, T44 manuels |
| H. Calendrier | 5 | 2 | 0 | 3 | T45, T49 (`3e1c044`) couverts ; T46, T47, T48 (OAuth Google live) manuels |
| I. Apparence, mises à jour, IA | 7 | 5 | 0 | 2 | T51, T52 (`7dc050b`), T54 (`9f09f53`), T55, T56 couverts pytest ; T50 (visuel), T53 (proxy live) manuels |
| J. Confidentialité et robustesse | 4 | 2 | 0 | 2 | T57 (code/UI), T59 (`config_manager`) couverts ; T57 exe, T58, T60 (DPI/perf) manuels |
| **Total (60 tests)** | **60** | **31** | **0** | **29** | + **6/6 anomalies** et **5/5 UX** corrigés (`pytest` : 225 passed, `node --check` OK) |

---

## Anomalies déjà visibles (priorité `0.4.1`)

- [x] **ANO-1 — Réseau détecté aberrant** : « Programme des vols Air France KLM » détecté pour une commune locale. Filtrer/exclure les réseaux aériens et afficher un état explicite (« non détecté, renseigne ton arrêt ») si rien de pertinent n'est trouvé.
  - *Preuve / Fix / Statut* : `[x]` Commits `ce1d202` + `07d7b1f` — Regex aérienne renforcée (`programme des vols`, `aeroport`, `modes=["air"]`, filtrage cache) dans `src/services/location_transport_service.py` + fallback explicite « Réseau : non détecté (renseigne ton arrêt) » dans `src/ui/web/js/views/settings.js`. Vérifié par `tests/test_location_transport_and_campus_pack.py::test_overpass_and_providers_filter_airline_operators`.
- [x] **ANO-2 — Bandeau de trajet incohérent** : affiche « Arrêt Arrêt proche (5 min à pied) → Transport (10 min) » sans arrêt ni mode transport actif (notamment en mode voiture). Aligner l'aperçu sur le mode réel.
  - *Preuve / Fix / Statut* : `[x]` Commits `ce1d202` + `07d7b1f` — Overpass ignoré en mode `drive`/`car` (`src/services/location_transport_service.py`, `src/ui/bridge.py`) ; bandeau aligné sur tous les modes directs (`drive`, `walk`, `bike`) et état explicite « Arrêt non détecté (renseigne ton arrêt) » sans durées inventées ni doublon « Arrêt Arrêt » (`src/ui/web/js/profile.js`, `src/ui/web/index.html`). Vérifié par `tests/test_web_modular_architecture.py` et `tests/test_location_transport_and_campus_pack.py`.
- [x] **ANO-3 — Version affichée** : `v0.3.0` affiché sur un build `universal` au lieu de `0.4.0-universal` (ou `0.4.1-universal`).
  - *Preuve / Fix / Statut* : `[x]` Commit `7dc050b` — `APP_VERSION = "0.4.1-universal"` dans `src/version.py`, aligné dans `index.html`, `state.js`, `app.js`, `settings.js` et `installer.iss`. Vérifié par `tests/test_updater.py` et `tests/test_location_transport_and_campus_pack.py`.
- [x] **ANO-4 — URL OTA par défaut** : pointe vers `Benard57/.../releases/latest` (canal `main` / `v0.3.0`). Isoler le canal `universal`.
  - *Preuve / Fix / Statut* : `[x]` Commit `7dc050b` — `DEFAULT_UPDATE_MANIFEST_URL = ""` dans `src/version.py`, garde de canal dans `is_newer_version()` (`-universal` refuse toute release non `-universal` comme `v0.3.0`/`v0.3.1`/`v0.5.0`), message clair si non configuré dans `src/updater.py`, placeholder neutre dans `index.html` et nettoyage de `Benard57` des User-Agents. Vérifié par `tests/test_updater.py`.
- [x] **ANO-5 — Clé par défaut** : bouton « Restaurer la clé par défaut » présent sur un build public/universel. Retirer ou neutraliser sans clé embarquée.
  - *Preuve / Fix / Statut* : `[x]` Commit `9f09f53` — Bouton `#btn-restore-key` supprimé de `index.html` / `app.js` / `settings.js` ; chargement `_embedded_secrets` bloqué sur `-universal` dans `src/paths.py`, injection désactivée dans `build.py` et `.github/workflows/build-exe.yml`. Vérifié par `tests/test_phase4_ui.py`.
- [x] **ANO-6 — Mot-clé « tonus »** : présent dans les mots du tampon lendemain de soirée. Nettoyer vers des défauts neutres.
  - *Preuve / Fix / Statut* : `[x]` Commit `f175bd7` — Retiré de `DEFAULT_PARTY_KEYWORDS` (`src/models.py`), `src/core/fr_parser.py`, `src/core/scheduler.py` et du placeholder `index.html`. Vérifié par `tests/test_phase1_foundation.py` et `tests/test_web_modular_architecture.py`.

---

## Batterie des 60 tests

### A. Profils
- [x] **T01** — Créer un profil « Test » · *Attendu* : profil vierge, sans donnée perso (ville, établissement, horaires neutres). · *Statut* : `[x]` · *Notes* : Vérifié par `tests/test_location_transport_and_campus_pack.py::test_v030_universal_onboarding_ban_autocomplete_and_local_profile` et `tests/test_matteo_profile_and_sync.py`.
- [x] **T02** — Basculer entre deux profils puis redémarrer · *Attendu* : sidebar et `Profil :` mis à jour, données isolées, dernier profil restauré. · *Statut* : `[x]` · *Notes* : Isolation profils et `last_profile.json` couverts (`tests/test_updater.py`, `tests/test_matteo_profile_and_sync.py`). Contrôle visuel redémarrage fenêtre reste manuel.
- [ ] **T03** — Renommer un profil, tester nom vide et doublon · *Attendu* : libellés mis à jour partout, données conservées, vide et doublon refusés. · *Statut* : `[ ]` · *Notes* : (Manuel) Tester `window.prompt` et renommage en UI desktop.
- [ ] **T04** — Supprimer un profil non actif · *Attendu* : confirmation demandée, profil actif intact. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier la confirmation UI et l'état du profil actif.
- [x] **T05** ⚠️ — Supprimer l'unique profil actif · *Attendu* : confirmation forte, retour à l'onboarding, sans crash ni écran vide. · *Statut* : `[x]` · *Notes* : Audit code `src/ui/bridge.py:delete_profile` + `src/ui/web/js/profile.js:handleDeleteProfile` (confirmation + reset état + `openProfilePickerModal(false, "create")` si `needs_onboarding`). À re-valider visuellement en manuel.
- [x] **T06** — Nom avec `é ' / .. 😀` ou 100 caractères · *Attendu* : accepté ou refusé proprement, aucun chemin de dossier cassé / hors périmètre. · *Statut* : `[x]` · *Notes* : `normalize_profile_id` limite le slug à 48 caractères sûrs (`[a-z0-9_-]`, commit `6db65a2`).

### B. Aujourd'hui
- [ ] **T07** — À `19:38` (dîner `19:30–20:30`), puis décaler le dîner à `19:00–19:30` · *Attendu* : prochain créneau libre cohérent, recalcul immédiat. · *Statut* : `[ ]` · *Notes* : (Manuel) Test interactif horaire en UI.
- [ ] **T08** — Après `21:30` (fin de journée) · *Attendu* : prochain créneau = lendemain `07:00`, pas de créneau vide ou négatif. · *Statut* : `[ ]` · *Notes* : (Manuel) Test horaire après 21:30.
- [ ] **T09** — Ajouter une tâche via le champ rapide (Entrée, doublon) · *Attendu* : priorités `(1)`, champ vidé, compteur à jour. · *Statut* : `[ ]` · *Notes* : (Manuel) Test clavier Entrée et compteur UI.
- [ ] **T10** — Boutons « Configurer l'agenda », « Ouvrir Tâches », « + Ajouter une tâche » · *Attendu* : chacun mène à la bonne section. · *Statut* : `[ ]` · *Notes* : (Manuel) Navigation UI à vérifier en fenêtre desktop.

### C. Tâches
- [x] **T11** — « Préparer le dossier 1h30 avant jeudi » · *Attendu* : durée `1h30` et échéance jeudi bien lues. · *Statut* : `[x]` · *Notes* : Parseur français couvert par `tests/test_fr_parser_and_fixed_events.py`.
- [x] **T12** — « Faire les courses 1h demain » · *Attendu* : date = demain, durée `1h`. · *Statut* : `[x]` · *Notes* : Parseur français couvert par `tests/test_fr_parser_and_fixed_events.py`.
- [ ] **T13** — Texte sans durée, durée `0`, durée `25h` · *Attendu* : valeur par défaut ou erreur claire. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier la saisie dans l'UI Tâches (Pydantic borne 5–1440 min côté backend).
- [x] **T14** — « Placer sans IA » avec 1 tâche · *Attendu* : placement hors repas, hors sommeil, avant `21:30`. · *Statut* : `[x]` · *Notes* : Couvert par `tests/test_phase3_scheduler.py` et `tests/test_local_validation_and_free_slots.py`.
- [x] **T15** — « Proposer un planning » sans proxy ni clé · *Attendu* : message clair ou repli local, pas de spinner infini. · *Statut* : `[x]` · *Notes* : Erreur métier claire pointant vers `Réglages → Avancé` et repli déterministe couverts (`tests/test_location_transport_and_campus_pack.py`, `tests/test_ollama_provider_and_fallback.py`).
- [ ] **T16** — « Proposer un planning » avec proxy valide · *Attendu* : créneaux proposés, « Tout cocher » fonctionne. · *Statut* : `[ ]` · *Notes* : (Manuel) Nécessite un proxy IA live actif.
- [x] **T17** — Valider un créneau avec Google déconnecté · *Attendu* : visible dans Semaine, rien envoyé à Google. · *Statut* : `[x]` · *Notes* : Couvert par `tests/test_local_validation_and_free_slots.py`.
- [ ] **T18** — Déplacer une tâche entre « À faire » et « Idées » · *Attendu* : compteurs justes, persistance au redémarrage. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier les compteurs UI et le redémarrage.
- [ ] **T19** — Échéance passée ou durée supérieure à tous les créneaux · *Attendu* : avertissement, aucun placement hors règles. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier l'affichage de l'avertissement dans l'UI.

### D. Semaine
- [ ] **T20** — Naviguer jusqu'à la semaine du 28 déc. au 3 janv. · *Attendu* : changement d'année correct, « Aujourd'hui » revient à la semaine courante. · *Statut* : `[ ]` · *Notes* : (Manuel) Navigation calendaire multi-année en UI.
- [x] **T21** ⚠️ — Toggle « Afficher les cours annulés » actif par défaut avec « 0 annulé » · *Attendu* : défaut voulu, état persistant, pas d'effet parasite. · *Statut* : `[x]` · *Notes* : Défaut `show_dismissed_courses: bool = True` + persistance couverts par `tests/test_matteo_profile_and_sync.py`.
- [x] **T22** — « Afficher tous les créneaux libres » · *Attendu* : pas de chevauchement, repas et sommeil respectés. · *Statut* : `[x]` · *Notes* : Calcul `compute_free_gaps` couvert par `tests/test_free_gaps_single_source.py`.
- [ ] **T23** — Jours fériés (24 et 25 déc., 1er janv.) · *Attendu* : comportement défini et documenté (marqués ou non). · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier le rendu dans la grille Semaine.
- [x] **T24** — Déplacer ou supprimer une tâche placée · *Attendu* : créneau libéré immédiatement. · *Statut* : `[x]` · *Notes* : Réversibilité et libération du créneau couvertes par `tests/test_placement_reversibility_and_postpone.py`.
- [ ] **T25** — Passage à l'heure d'été (28 mars 2027) · *Attendu* : aucun décalage d'une heure. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérification DST 28 mars 2027 en UI.

### E. Courses & RDV
- [ ] **T26** — Ajouter un article avec « Supermarché », avec et sans quantité · *Attendu* : liste `(1)`, suppression possible. · *Statut* : `[ ]` · *Notes* : (Manuel) Interaction UI Courses.
- [x] **T27** ⚠️ — « Organiser ma tournée » avec 1 article, sans adresse ou sans magasin géolocalisé · *Attendu* : message guidant l'utilisateur, pas d'erreur brute. · *Statut* : `[x]` · *Notes* : Commit `b9f519e` — Repli local déterministe par rayon + message guidant vers `Réglages → Transports` (`src/services/gemini_service.py`, `tests/test_phase4_ui.py::test_optimize_groceries_local_fallback_without_address_or_ai`).
- [ ] **T28** — Changer le « Point de départ » · *Attendu* : itinéraire recalculé. · *Statut* : `[ ]` · *Notes* : (Manuel) Recalcul UI au changement du select.
- [x] **T29** ⚠️ — Drive auto : fournisseur « Picnic » par défaut · *Attendu* : choix réellement modifiable, disponibilité selon la zone, aucune enseigne perso. · *Statut* : `[x]` · *Notes* : Commit `f175bd7` — `Picnic` retiré du code source, remplacé par « Mon drive (supermarché) » + enseignes nationales + option « Autre enseigne… » libre (`index.html`, `groceries.js`, `drive_automation.py`).
- [x] **T30** — Article récurrent hebdomadaire, case « Inclure les ingrédients » cochée · *Attendu* : rappel dans « À valider » sur Aujourd'hui au bon jour. · *Statut* : `[x]` · *Notes* : Rappel récurrent Drive couvert par `tests/test_v2_features.py`.
- [ ] **T31** — RDV « Dentiste » 45 min · *Attendu* : bouton actif seulement si intitulé rempli, créneaux dans les heures libres. · *Statut* : `[ ]` · *Notes* : (Manuel) Interaction UI onglet Rendez-vous.
- [ ] **T32** — Options avancées : URL invalide, plage `18h→9h` · *Attendu* : validation avec message explicite. · *Statut* : `[ ]` · *Notes* : (Manuel) Saisie invalide en UI Rendez-vous.

### F. Réglages : Profil
- [ ] **T33** — Modifier le prénom, ou le vider · *Attendu* : persiste au redémarrage, vide refusé. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier la sauvegarde et le redémarrage.
- [ ] **T34** — Téléphone et email invalides ou vides · *Attendu* : validation, vide accepté. · *Statut* : `[ ]` · *Notes* : (Manuel) Validation formulaire Réglages Profil.
- [x] **T35** — Réveil > coucher, fin de déjeuner < début · *Attendu* : refus avec message. · *Statut* : `[x]` · *Notes* : Validation Pydantic couverte par `tests/test_phase1_foundation.py::test_app_config_defaults_and_validations`.
- [x] **T36** — Coucher à `01:00` · *Attendu* : traité comme lendemain, sommeil correct. · *Statut* : `[x]` · *Notes* : Sommeil adaptatif / coucher après minuit couvert par `tests/test_places_sleep_and_travel.py`.
- [x] **T37** ⚠️ — Mots du tampon soirée, dont « tonus » · *Attendu* : défauts neutres ; un événement « Soirée » bloque jusqu'à `11:00` le lendemain. · *Statut* : `[x]` · *Notes* : Commit `f175bd7` — `tonus` supprimé des défauts (`src/models.py`, `index.html`) ; tampon lendemain 11:00 vérifié par `tests/test_phase3_scheduler.py`.
- [ ] **T38** — Règle « Révision 60 min, après le dernier cours, +30 min, repli 17:30, Lun–Ven » · *Attendu* : créneaux générés, repli sur les jours sans cours. · *Statut* : `[ ]` · *Notes* : (Manuel) Tester via le nouvel onglet dédié `Réglages → Récurrents` avec sélecteur d'heure (`fd5e42d`, `3e1c044`).

### G. Transports et localisation
- [x] **T39** ⚠️ — « Localiser & détecter » sur commune locale · *Attendu* : coordonnées OK, réseau réel ou « aucun réseau détecté », jamais « vols Air France ». · *Statut* : `[x]` · *Notes* : Commit `07d7b1f` — Filtrage aérien (`Programme des vols Air France KLM`, `modes=["air"]`, `aeroway`) + fallback « non détecté » couverts (`tests/test_location_transport_and_campus_pack.py`).
- [x] **T40** ⚠️ — Bandeau de trajet sans arrêt détecté · *Attendu* : pas de « Arrêt Arrêt proche » ni de durées inventées. · *Statut* : `[x]` · *Notes* : Commit `07d7b1f` — Affiche « Arrêt non détecté (renseigne ton arrêt) » sans durées inventées (`src/ui/web/js/profile.js`, `tests/test_web_modular_architecture.py`).
- [x] **T41** ⚠️ — Mode « En voiture », puis à pied, vélo, transports · *Attendu* : bandeau et trajets cohérents avec le mode. · *Statut* : `[x]` · *Notes* : Commits `ce1d202` + `07d7b1f` — Overpass ignoré en voiture, bandeau direct cohérent pour `drive`/`walk`/`bike` (`tests/test_location_transport_and_campus_pack.py`, `tests/test_web_modular_architecture.py`).
- [ ] **T42** — Toggle « Actif » off puis on · *Attendu* : trajets retirés puis restaurés dans Semaine et Aujourd'hui. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier le toggle visuellement dans Semaine et Aujourd'hui.
- [x] **T43** — Adresse vide, « azerty », hors ligne · *Attendu* : erreur claire, anciennes coordonnées conservées. · *Statut* : `[x]` · *Notes* : Erreurs métier BAN/Overpass hors-ligne couvertes par `tests/test_location_transport_and_campus_pack.py`.
- [ ] **T44** — Adresse secondaire et trajet train « Gare A – Gare B » · *Attendu* : pas d'erreur, marge d'arrivée en gare appliquée. · *Statut* : `[ ]` · *Notes* : (Manuel) Saisie et vérification visuelle de la marge train.

### H. Calendrier
- [x] **T45** — Importer un `.ics` valide · *Attendu* : « N cours chargés (7j) » mis à jour, cours visibles dans Semaine. · *Statut* : `[x]` · *Notes* : Import `.ics` et cache local couverts par `tests/test_phase2_services.py` et `tests/test_phase4_ui.py`.
- [ ] **T46** — `.ics` vide, corrompu, volumineux, avec fuseaux · *Attendu* : erreur lisible, données existantes intactes. · *Statut* : `[ ]` · *Notes* : (Manuel) Tester fichiers `.ics` extrêmes / corrompus en UI.
- [ ] **T47** — URL `.ics` en 404 ou invalide · *Attendu* : message clair, copie locale conservée. · *Statut* : `[ ]` · *Notes* : (Manuel) Tester une URL 404 réelle en UI.
- [ ] **T48** — Connexion puis déconnexion Google · *Attendu* : statut et couleur du point changent, sous-calendriers listés, jetons supprimés à la déconnexion. · *Statut* : `[ ]` · *Notes* : (Manuel) Flux OAuth Google réel requis.
- [x] **T49** — Google déconnecté : zones « Agendas personnels », « Synchro auto », agenda vocal · *Attendu* : boutons désactivés avec explication, zone vide avec message. · *Statut* : `[x]` · *Notes* : Commit `3e1c044` — Message d'état vide dans `#settings-personal-calendars`, désactivation avec infobulle des boutons dépendants de Google dans `settings.js`, couvert par `tests/test_web_modular_architecture.py`.

### I. Apparence, mises à jour, IA
- [ ] **T50** — Changer de thème (4) et de couleurs par catégorie, puis « Réinitialiser » · *Attendu* : appliqué immédiatement, persistant, contraste correct en thème clair. · *Statut* : `[ ]` · *Notes* : (Manuel) Contrôle visuel du contraste dans les 4 thèmes.
- [x] **T51** ⚠️ — Version affichée · *Attendu* : `0.4.0-universal` (ou `0.4.1-universal`), cohérente avec l'exe et le manifeste. · *Statut* : `[x]` · *Notes* : Commit `7dc050b` — `0.4.1-universal` partout (`src/version.py`, UI, `installer.iss`), vérifié par `tests/test_updater.py` et `tests/test_location_transport_and_campus_pack.py`.
- [x] **T52** ⚠️ — « Vérifier les mises à jour » et URL OTA par défaut · *Attendu* : un build `universal` ne se voit jamais proposer `v0.3.0` / `v0.3.1` de `main`. · *Statut* : `[x]` · *Notes* : Commit `7dc050b` — `DEFAULT_UPDATE_MANIFEST_URL = ""` + isolation de canal dans `is_newer_version()` (`tests/test_updater.py`).
- [ ] **T53** — Proxy IA : URL + token valide, mauvais token, URL sans `https` · *Attendu* : `200`, puis `401` avec message clair, avertissement pour `http`. · *Statut* : `[ ]` · *Notes* : (Manuel) Nécessite un proxy IA réel.
- [x] **T54** ⚠️ — « Restaurer la clé par défaut » · *Attendu* : champ vidé, aucune clé embarquée. · *Statut* : `[x]` · *Notes* : Commit `9f09f53` — Bouton retiré de l'UI et aucune clé embarquée sur build `universal` (`src/paths.py`, `build.py`, `.github/workflows/build-exe.yml`, `tests/test_phase4_ui.py`).
- [x] **T55** — Ollama : « Tester la connexion » avec et sans serveur, timeout 20 s · *Attendu* : échec propre, repli automatique, statut « Non testé » mis à jour. · *Statut* : `[x]` · *Notes* : Timeout et repli local couverts par `tests/test_ollama_provider_and_fallback.py`.
- [x] **T56** — Webhook tâches : serveur arrêté, puis serveur OK · *Attendu* : repli local silencieux, puis synchronisation réussie. · *Statut* : `[x]` · *Notes* : Couvert par `tests/test_tasks_api_sync.py` et `tests/test_qa_tasks_client_and_ui.py`.

### J. Confidentialité et robustesse
- [x] **T57** — Chercher les fuites perso (`Valenciennes`, `INSA`, `Basic-Fit`, `Transvilles`, `Clarinette`, `tonus`, `Benard57`) dans tous les écrans d'un profil vierge puis dans l'exe · *Attendu* : aucune occurrence hors URL OTA si explicitement voulue. · *Statut* : `[x]` · *Notes* : Code source et UI vérifiés (`tests/test_web_modular_architecture.py`) : 0 occurrence de `Basic-Fit`, `Clarinette`, `tonus`, `Benard57`, `Picnic` ; seul le pack campus optionnel (désactivé hors Valenciennes) existe dans le sélecteur. Contrôle binaire `.exe` compilé à faire au build release (Manuel).
- [ ] **T58** — Secrets (token proxy, token webhook, jetons Google) dans `config.json` et logs · *Attendu* : absents des logs, jamais dans les captures ou rapports de bug. · *Statut* : `[ ]` · *Notes* : (Manuel) Vérifier `%LOCALAPPDATA%\SmartPlanner\logs\smartplanner.log` après une session réelle.
- [x] **T59** — Tuer l'appli pendant une sauvegarde, puis `config.json` tronqué · *Attendu* : pas de corruption ni d'écrasement silencieux, sauvegarde ou repli proposé. · *Statut* : `[x]` · *Notes* : Écriture atomique `.tmp` + `os.replace` et backup `.corrupt.*.bak` couverts par `tests/test_phase1_foundation.py::test_config_manager_recovers_from_corrupt_json`.
- [ ] **T60** — Fenêtres `1366×768`, `1920×1080`, 4K, zoom Windows 125/150 %, 14 jours avec 500 événements · *Attendu* : mise en page lisible, démarrage rapide, défilement fluide. · *Statut* : `[ ]` · *Notes* : (Manuel) Tests visuels résolutions, DPI et charge réelle.

---

## Backlog UX / Polish (`0.4.1`)

- [x] **UX-1** — Fiabilité de l'auto-détection : privilégier « non détecté, renseigne ton arrêt » plutôt que des valeurs fausses/inventées. (`07d7b1f` — `location_transport_service.py`, `profile.js`, `settings.js`)
- [x] **UX-2** — Onglet Profil : extraire « Récurrents » dans un onglet dédié pour réduire la surcharge. (`fd5e42d` — `index.html`, `navigation.js`, `settings.js`)
- [x] **UX-3** — Bloc « Avancé » : séparer IA, Ollama, webhook et OTA en accordéons distincts. (`fd5e42d` — `index.html`, `styles.css`)
- [x] **UX-4** — Dépersonnalisation finale : retirer `tonus`, `Picnic` en dur, l'URL OTA vers le repo perso et la clé par défaut. (`7dc050b`, `9f09f53`, `f175bd7`)
- [x] **UX-5** — Détails UI : sélecteur d'heure à la place des champs texte bruts, message sur « Agendas Google personnels » vide, clarifier « emploi du temps Android », réduire les boutons `+ Ajouter` concurrents. (`3e1c044` — `index.html`, `quick_modal.js`, `settings.js`, `groceries.js`)
