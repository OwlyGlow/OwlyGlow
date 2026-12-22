# Réponses aux questions du control plane

Ce document répond, point par point, aux questions d'un control plane qui crée des branches, clone un cluster CDC branché en réplication logique et peut promouvoir une branche en production. Chaque réponse s'appuie sur un test reproductible (`docker-compose/contract_tests/`) et sur la ligne de code qui explique le comportement observé.

- **Version testée** : `origin/main` ffbb386d1, PostgreSQL 17.12. Images `ghcr.io/owlyglow/neon:latest` et `compute-node-v17:latest`, construites à partir de ce commit.
- **Corrections** : branche `test/control-plane-contract`, au-dessus de ffbb386d1 : six correctifs, les tests de contrat, deux correctifs de la CI et ce document. Les commits de code sont poussés en `ci/control-plane-contract`.
- **Validation CI** : run 50899600530 sur 74024a305, vert dès la première tentative. Les 8 jobs de tests de régression (x64 et arm64, avec et sans LFC) passent, y compris les tests ajoutés listés plus bas.
- **Déploiements** : uniquement des déploiements de test, jamais la production.
  - Topologie **a** : `docker-compose.yml` du dépôt, avec un pageserver sans storage controller (`control_plane_emergency_mode`) et 3 safekeepers.
  - Topologie **b** : `docker-compose/contract_tests/docker-compose.storcon.yml`, avec un storage controller, 2 pageservers et 4 safekeepers. Les tests y jouent le control plane : ils reçoivent `notify-attach`/`notify-safekeepers` et relaient chaque changement au compute par `POST /configure`.
- **Écrivain continu** : une boucle de courtes transactions `INSERT` en autocommit qui enregistre la latence de chaque commit (`harness.py`, classe `Writer`). Le critère **I0** est : aucune erreur, et aucun commit au-delà de 1 s pendant l'opération.
- **Mesures** : elles sont dans `docker-compose/contract_tests/results/<test>.json`. Le sous-dossier `results/patched/` contient les mêmes tests A1 rejoués avec une image dont seul `neon.so` porte le correctif du walproposer.

Toutes les références de code renvoient à ffbb386d1, sauf mention « après correction ».

## Synthèse

| Point | Question | Réponse | Mesures | Preuve (test, ligne de code) | Correction faite (commit) ou proposée |
|---|---|---|---|---|---|
| **A1** [EXIGENCE] | Un `term_bump` sur une majorité de safekeepers empêche-t-il un compute vivant de commiter ? | **Non** avec `term_bump`. **Oui** avec l'opération « clôturer la timeline » ajoutée, sous condition (voir la colonne de droite et § A1). | `term_bump` sur 2 safekeepers sur 3 : 4 959 commits confirmés après le bump, walproposer réélu au terme 4 environ 1 s plus tard, commit max 1 042 ms, compute toujours `running`.<br>Clôture avant correction : efficace sous charge (0 commit après), **inefficace** sur une timeline au repos (3 427 commits après).<br>Clôture après correction : 0 commit après, sous charge comme au repos ou sur un compute qui vient de démarrer ; durée 0,45 à 1,8 s ; l'ancien Postgres s'arrête (PANIC). | `test_a_fencing.py::test_a1_term_bump_majority`, `test_a1_fence_timeline[busy,idle,pristine]` ; `results/test_a1_*.json`, `results/patched/*.json`.<br>`safekeeper/src/state.rs:245` : `term_bump` ne change que `acceptor_state.term`.<br>`pgxn/neon/walproposer.c:1841` : FATAL « rejected our request ».<br>`walproposer_pg.c:701` : `bgw_restart_time = 1`.<br>`walproposer.c:1427` : redémarrage accepté si le dernier terme est le sien.<br>`walproposer.c:1269` : sync-safekeepers sort sans écrire de terme. | **Faits** : aff1b3d19 (mode « fence » de sync-safekeepers, refus de reprendre une timeline, test `test_fence_timeline`) ; 9490e49c2 (`compute_ctl` ne relance plus sync-safekeepers après un crash, sinon il interrompt le nouveau primaire).<br>**Conditions** : `restart_after_crash=off` (`compute/manifest.yaml:82`).<br>Validé par la CI (run 50899600530). |
| **A2** | Que fait `compute_ctl` quand son walproposer perd le mandat ? Que voient les clients ? | **Rien** si le mandat est repris (après un `term_bump`) : le walproposer redémarre seul en environ 1 s, Postgres et `compute_ctl` ne bougent pas. Si Postgres meurt (clôture, kill), `compute_ctl` **ne le relance pas** et sort avec le code 1. | Après un `term_bump` : statut `running`, `pg_postmaster_start_time` inchangé, une pause de commits d'environ 1 s.<br>Après la mort de Postgres : `Postgres exited with code signal: 9`, conteneur sorti avec le code 1, clients en erreur `terminating connection due to unexpected postmaster exit` ou `server closed the connection unexpectedly`. Un commit en attente de réplication ne reçoit jamais de succès. | `test_a2_compute_ctl_after_postgres_exit`, `test_a1_term_bump_majority`.<br>`compute_tools/src/compute.rs:700-704` (attend Postgres, puis sort) ; `compute.rs:1126-1162` (nettoyage). | — |
| **A3** | Une fois le compute mort, quel est le bon dernier LSN commité : `max(commit_lsn)` ou le `flush_lsn` de la majorité ? | **Le `flush_lsn` de la majorité**, c'est-à-dire le LSN que renvoie sync-safekeepers (ou l'opération de clôture). `max(commit_lsn)` peut être en retard. | 5 kills en cours d'écriture : dans 2 cas sur 5, `max(commit_lsn)` était **inférieur** au `flush_lsn` majoritaire. Le pageserver n'avait que `commit_lsn` tant que sync-safekeepers n'avait pas tourné. Le LSN renvoyé par sync-safekeepers était égal au `flush_lsn` majoritaire dans 5 cas sur 5. Aucun commit confirmé perdu.<br>**Mais** un commit annulé pendant l'attente de réplication est acquitté au client (succès + WARNING) puis **absent** après la clôture. | `test_a3_last_committed_lsn`, `test_a3_cancelled_commit_is_acknowledged`.<br>`safekeeper/src/safekeeper.rs:1255-1281` (`commit_lsn` mis à jour en retard) ; `walproposer.c:1139-1146` (choix du donneur) ; `vendor/postgres-v17/src/backend/replication/syncrep.c:317-325` (annulation = WARNING, transaction déjà commitée localement). | **Proposée** : refuser l'acquittement d'un commit annulé pendant l'attente de réplication (§ Exigences non satisfaites, n° 2). |
| **B1** | Le compute de la timeline détachée doit-il redémarrer ? | **Non.** | 0 erreur, commit max 38 ms, pas de redémarrage du postmaster, statut `running`. `libpagestore` se reconnecte seul au reset du tenant. | `test_b_detach.py::test_b_detach_ancestor` ; `results/test_b_detach_ancestor.json`. | — |
| **B2** | Règles de reparentage des sœurs et des enfants ? | Les sœurs de même parent avec `ancestor_lsn <= LSN de la branche détachée` sont reparentées sous la branche détachée. Les sœurs plus récentes restent sur le parent. Les enfants de la branche détachée ne bougent pas. Le mode v1 exige un ancêtre racine. | S_early et S_same ont été reparentées ; S_late reste sur P ; G (enfant de C) reste sur C. | `test_b_detach_ancestor` ; `pageserver/src/tenant/timeline/detach_ancestor.rs:1268` (règle `<=`), `:370-373` (ancêtre racine). | — |
| **B3** | La réplication logique parent → détachée survit-elle ? Le slot du parent reste-t-il valide ? | **Oui** pour les deux. | La souscription a continué de recevoir (670 puis 852 lignes) ; le slot sur P est resté `active`, `wal_status=reserved`, `restart_lsn` en progression. | `test_b_detach_ancestor`. | — |
| **B4** [EXIGENCE] | Effet sur l'ancêtre ? | **Oui sous condition** (I0 respecté dans les mesures). Le detach **réinitialise tout le tenant** : arrêt puis réattachement de toutes ses timelines, en 120 à 160 ms ici. Ce temps croît avec la taille du tenant. | Écrivain du parent : 0 erreur, max 32 ms (58 ms dans une seconde mesure).<br>Lectures du parent hors cache (table de 59 Mo, `shared_buffers` 16 Mo, sans LFC) : 0 erreur, max 222 ms (130 ms avant le detach). | `test_b_detach_ancestor`, `test_b4_detach_parent_cache_misses` ; journal du pageserver : `timeline_shutdown{shutdown_mode=Reload}` pour toutes les timelines, puis `attach` et `activation attempt finished`.<br>`detach_ancestor.rs:956-962`, `tenant/mgr.rs:2147` (arrêt `Reload` du tenant). | Risque résiduel I0 (§ Risques I0, n° 3). |
| **C1** | Où est retenu le WAL d'un slot inactif ? Qu'est-ce qui grossit ? | **Uniquement le `pg_wal` local du compute**, jusqu'au prochain redémarrage. Les safekeepers et le stockage objet ne tiennent pas compte des slots. Après un redémarrage, le slot reste décodable : le walsender relit l'ancien WAL depuis les safekeepers. | Après 128 Mio de WAL avec un slot inactif : `pg_wal` du compute = 192 Mio (le segment le plus ancien est celui du `restart_lsn` du slot). Après redémarrage : `pg_wal` = 1 segment (16 Mio), décodage depuis le `restart_lsn` OK (`[walsender] closing remote connection as available_lsn ... crossed`).<br>Topologie a : les safekeepers **ne purgent jamais** leur WAL (203 Mo par safekeeper pour cette timeline, `remote_consistent_lsn_visible` = 0/0), avec ou sans slot. | `test_c_slots.py::test_c1_inactive_slot_retention`.<br>Horizon des safekeepers sans les slots : `safekeeper/src/remove_wal.rs:17-33`. WAL distant supprimé seulement avec la timeline : `wal_backup.rs:653-712`. Lecture distante : `pgxn/neon/neon_walreader.c:174-199`.<br>Topologie a : `pageserver/src/deletion_queue/validator.rs:139-178`, `walreceiver_connection.rs:544`. | Topologie a : voir § Exigences non satisfaites, n° 3. |
| **C2** [EXIGENCE] | `max_slot_wal_keep_size` borne-t-il la rétention (unreserved → lost) ? | **Oui sur le compute**, le seul endroit où un slot retient du WAL. **Mais l'état `lost` ne survivait pas à un redémarrage** : le slot revenait `unreserved` et décodable. **Corrigé.** | Avec 32 Mo : `reserved` à 16 et 32 Mio écrits, puis `lost` (`invalidation_reason=wal_removed`) à 48 Mio ; décodage refusé ; `pg_wal` = 64 Mio. Après `docker restart` puis nouveau conteneur : slot `unreserved`, `restart_lsn` restauré à 0/15A2630, décodage de nouveau possible (59 changements). | `test_c2_max_slot_wal_keep_size`.<br>`vendor/postgres-v17/src/backend/replication/slot.c:2138` : la sauvegarde via le pageserver est sautée quand `restart_lsn` est invalide, ce qu'est justement un slot invalidé (`slot.c:1721-1722`). | **Fait** : cadf9380a (sous-module v17 e3cce7ee5 + `pageserver/src/basebackup.rs` + test `test_invalidated_slot_survives_restart`), validé par la CI (run 50899600530).<br>**Limite restante** : un slot invalidé par le checkpoint d'arrêt lui-même n'est pas persisté. Ce checkpoint invalide les slots après avoir écrit son enregistrement, quand plus aucun WAL ne peut être écrit (`xlog.c:7390`, puis `:7479`). Le slot revient alors dans son état précédent. Un `CHECKPOINT` juste avant l'arrêt rend ce cas peu probable. |
| **C3** [EXIGENCE] | Le slot survit-il à un redémarrage et à un changement d'hôte, en gardant sa position ? | **Oui sous condition.** Le slot et son `restart_lsn` survivent à tous les modes d'arrêt. `confirmed_flush_lsn` n'est persisté qu'au checkpoint suivant, ou quand `restart_lsn` avance (comportement standard de PostgreSQL). Il faut donc une livraison au moins une fois, côté consommateur. | `docker restart` (SIGTERM), `/terminate` + nouveau conteneur, SIGKILL + nouveau conteneur, checkpoint + SIGKILL : position conservée, 0 ligne relivrée.<br>Slot neuf consommé puis SIGKILL avant tout checkpoint : `confirmed_flush` revenu à la création, **100 lignes relivrées**. | `test_c3_slot_survives_restart_and_move`.<br>`logical.c:2024-2041` (sauvegarde quand `restart_lsn` avance) ; `logical.c:2059-2071` (`confirmed_flush` en mémoire) ; `slot.c:2138` (persistance via le pageserver). | — |
| **C4** | `logical_replication_monitor` : limites, valeurs élevées, recommandées, -1 ? | Deux réglages : `neon.logical_replication_max_snap_files` (10000) et `neon.logical_replication_max_logicalsnapdir_size` (8000 kB), tous deux `PGC_SIGHUP`, -1 = désactivé. Toutes les 10 s, le moniteur supprime **tous** les slots logiques sous le seuil, **actifs compris** (SIGTERM au walsender). **Bogues** : la limite de taille ne s'appliquait jamais, et `max_snap_files=0` lisait l'indice -1. **Corrigés.** | Défauts : rien supprimé (27 fichiers `.snap`, environ 4 Kio).<br>`max_snap_files=3` : slot inactif et slot actif mais en retard supprimés, consommateur à jour conservé.<br>Limite de taille 1 kB : rien supprimé (bogue).<br>`max_snap_files=0` : tous les slots logiques supprimés.<br>Un fichier `.snap` fait environ 150 octets. | `test_c4_logical_replication_monitor`, `test_c4_monitor_zero_files`.<br>`pgxn/neon/logical_replication_monitor.c:79` (taille jamais sommée), `:134` (indice -1), `:145`, `:333` (SIGTERM au propriétaire), `:23` (10 s). | **Fait** : b8ff047d4 (+ tests `test_obsolete_slot_drop_by_snapdir_size`, `test_obsolete_slot_drop_zero_snap_files`). Recommandations au § C4. |
| **C5** [EXIGENCE] | `drop_subscriptions_before_start: true` supprime-t-il les souscriptions héritées sans toucher au slot distant du parent ? | **Non avant correction** : seules les bases listées dans `spec.cluster.databases` étaient traitées, et la base `postgres` était ignorée. La branche gardait des souscriptions actives sur les slots du parent et **pouvait les consommer : perte de données pour le parent**. **Corrigé.** Sur les bases traitées, le slot distant est bien préservé (`SET (slot_name = NONE)`). | `databases: []` : aucune souscription supprimée, `drop_subscriptions_done` marqué quand même.<br>`databases: [appdb]` : `appdb` nettoyée et slot `sub_app` du publisher conservé ; `postgres` non nettoyée.<br>Parent arrêté 12 s : la branche prend le slot `sub_pg` et consomme 50 lignes ; au redémarrage, le parent a 20 lignes dans `postgres` contre 70 sur le publisher. | `test_c5_drop_subscriptions_before_start`.<br>`compute_tools/src/spec_apply.rs:235-241` (bases de la spec + `postgres`) ; `spec_apply.rs:1050` (`postgres` ignorée) ; `sql/drop_subscriptions.sql` ; `config.rs:359-364` ; `compute.rs:2197` (souscripteurs réactivés après la spec). | **Fait** : 249bcd800 (toutes les bases, y compris `postgres` et celles absentes de la spec ; test `test_subscriber_branching_all_databases`). Toujours requis : `skip_pg_catalog_updates: false`. Validé par la CI (run 50899600530). |
| **C6** [EXIGENCE] | `pg_create_logical_replication_slot` sous charge : durée, effet sur les écrivains, blocage par une longue transaction, interruption ? | **Oui.** Création en 0,1 s sous charge, sans effet sur les écrivains. Une transaction ouverte qui a un xid **bloque** la création jusqu'à sa fin. `statement_timeout` et `pg_cancel_backend` l'interrompent proprement, sans laisser de slot. | Sous charge : 0,097 s, commit max de l'écrivain 19 ms.<br>Derrière une transaction ouverte : attente `Lock/transactionid` ; `statement_timeout=5s` donne une erreur après 5,0 s ; `pg_cancel_backend` donne une erreur ; aucun slot restant. La création se termine 12 ms après le commit de la longue transaction.<br>Écrivain sur tout le test : 0 erreur, max 60 ms. | `test_c6_create_slot_under_load`. | — |
| **D1** [EXIGENCE] | Branche au LSN qui vient d'être commité, sous charge : p50/p99/max du parent, temps de création, premier SELECT ? | **Oui.** | 5 essais : création 0,037 à 0,107 s ; premier SELECT sur la branche après 1,9 à 3,4 s (démarrage du compute compris).<br>Parent pendant la création : max 5 à 54 ms ; pendant création + démarrage du compute : p50 5 à 11 ms, p99 34 à 62 ms, max 39 à 84 ms ; 0 erreur. Référence sans opération : p50 2,3 ms, p99 10 ms. | `test_d_branches.py::test_d1_branch_under_load`. | — |
| **D2** | L pas encore arrivé au pageserver : attente, erreur ou délai ? Contenu exactement celui du parent à L ? | **Attente** jusqu'à `wait_lsn_timeout` (300 s par défaut), puis **406**. Contenu **identique** au parent à L. | L à +256 Kio : création après 5,25 s d'attente. Contenu de la branche = celui d'un compute statique du parent à L (815 lignes, même md5), différent du parent actuel.<br>L jamais atteint : 406 « Timed out while waiting for WAL record » après 300,0 s. | `test_d2_branch_lsn_not_yet_at_pageserver`.<br>`pageserver/src/tenant.rs:2764-2777`, `pageserver_api/src/config.rs:661` (300 s), `http/routes.rs:703-706` (406). | — |
| **D3** | Protéger L : `pitr_interval` ou bail de LSN ? | **Bail de LSN** pour un L précis : renouvelable, 10 min par défaut, en mémoire seulement mais GC suspendu pendant une durée de bail après un attachement. `pitr_interval` protège une fenêtre glissante, pour tout le tenant. Un bail demandé trop tard (L sous le cutoff GC) est refusé (500). | Avec `pitr_interval=0` et bail de 30 s : GC a retiré 15 couches et en a gardé 23 pour le bail.<br>Branche au L protégé : OK (20 000 lignes). Branche à un L non protégé : 406 « less than latest GC cutoff ». Bail tardif : 500.<br>Via le storage controller, la réponse au bail était `null` (**corrigé**). | `test_d3_protect_lsn`.<br>`http/routes.rs:2233-2263` (bail), `:2253-2257` (500) ; `tenant.rs:190-199` (grâce après attachement), `:5040-5052` (406) ; `storage_controller/src/http.rs:705-709` (réponse `()`). | **Fait** : 3806d0be7 (le storage controller renvoie `valid_until`). |
| **D4** | Supprimer une timeline qui a des enfants ; archivage et coût ? | Suppression **refusée** (412) tant qu'il reste des enfants ; archivage du parent refusé tant qu'un enfant n'est pas archivé. L'archivage est rapide et l'offload automatique. Un compute ne démarre pas sur une timeline archivée. | 412 « Cannot delete timeline which has child timelines » ; 412 « non-archived child timelines ».<br>Archivage d'un enfant : 0,03 à 0,1 s ; retiré de la liste et présent dans `timeline_and_offloaded`.<br>Compute sur archivée : basebackup « timeline is archived ». Désarchivage : 0,33 à 0,44 s, compute prêt 2,1 à 3,5 s plus tard. | `test_d4_delete_parent_and_archival`.<br>`tenant/timeline/delete.rs:496-510`, `tenant.rs:2149-2170`, `page_service.rs:2689-2693`. Via le storage controller, le 412 devient 500 (`service.rs:5304-5317`). | — |
| **E1** | `current_setting('neon.timeline_id')` lisible par un non-superuser, stable au redémarrage, différent par branche ? | **Oui** aux trois. | Rôle non superuser : lecture OK de `timeline_id` et `tenant_id`. Même valeur après `docker restart` et dans un nouveau conteneur. Une branche affiche son propre id. | `test_e_identity.py::test_e1_timeline_id` ; `pgxn/neon/libpagestore.c:1486-1493`. | — |
| **E2** [EXIGENCE] | `SET` / `ALTER SYSTEM` refusés ou sans effet ? `PGC_POSTMASTER` ? | **Oui.** `context = postmaster`. Tout `SET` est refusé. `ALTER SYSTEM` est refusé au non-superuser ; accepté pour `cloud_admin` mais **sans effet** : la valeur est inchangée après reload, dans une nouvelle session et après redémarrage, et `postgresql.auto.conf` est vidé au démarrage. | SET, SET SESSION, `set_config`, ALTER ROLE/DATABASE SET : « cannot be changed without restarting the server ». ALTER SYSTEM (app) : « permission denied ». ALTER SYSTEM (`cloud_admin`) : valeur inchangée partout. | `test_e2_timeline_id_cannot_be_changed`.<br>`libpagestore.c:1486-1493` (`PGC_POSTMASTER`) ; `basebackup.rs:402-417` (`auto.conf` vide) ; `compute.rs:1200-1204` (PGDATA recréé à chaque démarrage). | — |
| **F1** | Détecter la topologie par API ? | **Oui**, par le storage controller : `GET /status` répond (topologie b) ou non (topologie a). Le pageserver seul n'expose pas son `control_plane_api`. | Voir § F1 pour les appels exacts et des exemples de réponses. | `test_f_storcon.py::test_f1_topology_detection_a/_b` ; `storage_controller/src/http.rs:2211` (`/status`), `:956-972` (`/control/v1/node`), `:877-893` (`/control/v1/tenant/:id`). | — |
| **F2** | `/notify-attach` et `/notify-safekeepers` : format, attente, reprises ; que reçoit le compute via `/configure` ; redémarrage ? | **Formats mesurés** (§ F2). Aucun redémarrage de Postgres. Pour un changement de pageserver : simple reload, I0 respecté. Pour un changement de safekeepers : **le walproposer redémarre** à chaque nouvelle liste, et **I0 n'est pas respecté** (1,26 s). | Migration à chaud du pageserver : 0,79 s, 1 `notify-attach`, `/configure` 26 ms, écrivain max 28 ms, 0 erreur.<br>Migration de safekeepers : 3 `notify-safekeepers` (générations 1, 2 conjointe, 3), 2 redémarrages du walproposer, écrivain **max 1 263 ms**.<br>Réponse 500 ou 423 : reprises à 2, 4, 8 puis toutes les 10 s, `migrate` renvoie 408 après 55 s. Réponse 400 : non réessayé, `migrate` renvoie 500, notification renvoyée plus tard. | `test_f2_notify_attach_live_migration`, `test_f2_notify_attach_failures`, `test_f2_notify_safekeepers`.<br>`storage_controller/src/compute_hook.rs:328-358` (formats), `:693-776` (réponses, reprises) ; `reconciler.rs:713-716` (pas de détachement avant notification) ; `pgxn/neon/walproposer_pg.c:428` (FATAL sur changement de liste), `:701` (1 s). | **Proposée** : § Exigences non satisfaites, n° 1 (I0 pendant une migration de safekeepers). |
| **F3** | Sharding : `pageserver_connstring` par shard ; déplacement d'un shard ? | Une URL par shard, dans l'ordre des numéros de shard, plus `shard_stripe_size`. Déplacement et découpage passent par `/configure`, sans redémarrage. | Tenant à 2 shards : `neon.pageserver_connstring = ps1,ps1`, `neon.stripe_size = 2048`. Déplacement du shard 1 : `ps1,ps2`, écrivain max 26 ms. Découpage 2 → 4 en 0,45 s : `ps1,ps2,ps1,ps2`, écrivain max 13 ms. 0 erreur, données intactes. | `test_f3_sharded_tenant` ; `libs/compute_api/src/spec.rs:110-128, 260-319` ; `libpagestore.c:1477-1484` (`PGC_SIGHUP`). | — |
| **F4** | `/configure` : à chaud, ou redémarrage ? Mode « jamais d'auto-suspend » ? | **Jamais de redémarrage.** Les réglages `sighup`/`user` s'appliquent ; les réglages `postmaster` sont **ignorés en silence** (`pending_restart`). `suspend_timeout_seconds` est **obligatoire**, mais `compute_ctl` ne suspend **jamais** lui-même : la suspension est l'affaire du control plane (-1 = jamais, par convention). `/configure` accepte aussi en silence un autre `timeline_id`. | `work_mem` et `statement_timeout` appliqués ; `shared_buffers` et `max_connections` en `pending_restart` ; `/configure` 19 ms, écrivain max 21 ms.<br>Spec sans `suspend_timeout_seconds` : 422. `suspend_timeout_seconds=5` puis 12 s d'inactivité : toujours `running`.<br>Autre `timeline_id` : 200, timeline inchangée. | `test_f4_configure_live`.<br>`compute.rs:2087-2174` (reconfiguration : reload, jamais de redémarrage) ; `spec.rs:208-211` ; `compute.rs:267-302` (validation sans contrôle du changement de timeline). | Proposée : refuser un changement de `tenant_id`, de `timeline_id` ou de mode (§ Risques I0, n° 6). |

## Détails par point

### A1. Clôturer une timeline

Un `term_bump` ne suffit pas. Le safekeeper se contente d'élever `acceptor_state.term` (`safekeeper/src/state.rs:245`). L'ancien walproposer prend un FATAL (`walproposer.c:1841`), puis le bgworker redémarre 1 s plus tard (`walproposer_pg.c:701`). Il est alors réélu avec un terme plus élevé, parce que `ProcessPropStartPos` accepte le redémarrage tant que le dernier terme du donneur est le sien (`walproposer.c:1427`). Le test de référence `test_term_bump` (`test_runner/regress/test_wal_acceptor.py`) vérifie d'ailleurs exactement cela : le compute continue d'écrire.

Lancer sync-safekeepers ne suffisait pas non plus sur une timeline au repos. Quand les safekeepers sont déjà synchronisés, il sort sans écrire son terme dans l'historique (`walproposer.c:1269`), et l'ancien compute se fait réélire (mesure : 3 427 commits après la « clôture »).

**Opération « clôturer la timeline »** (commits aff1b3d19 et 9490e49c2) :

1. Lancer `postgres --sync-safekeepers` avec `NEON_SYNC_SAFEKEEPERS_FENCE=1`, un PGDATA temporaire et `neon.safekeepers`, `neon.tenant_id` et `neon.timeline_id` de la timeline. Implémentation de référence : `docker-compose/contract_tests/fence.py` (`fence_timeline()`). En mode fence, le proposer est élu et écrit son terme dans l'historique d'un quorum, même sans WAL à synchroniser. Il affiche le LSN jusqu'auquel le WAL est commité : c'est le LSN à utiliser (point A3).
2. Vérifier qu'un quorum de safekeepers a ce terme pour `last_log_term` (`GET /v1/tenant/{t}/timeline/{tl}` sur chaque safekeeper). Sinon, recommencer : un ancien compute peut avoir été réélu entre-temps. `fence.py` réessaie jusqu'à 10 fois.

Résultat sur l'ancien compute :

- ses écritures sont refusées (terme inférieur) ;
- sa prochaine élection se termine par un PANIC, soit sur le contrôle existant (« collected propTermStartLsn … but basebackup LSN … »), soit sur le nouveau (« another proposer was elected in term N after our term M, not taking the timeline back ») ;
- avec `restart_after_crash=off`, Postgres s'arrête.

Mesures avec le correctif : 0 commit confirmé après la clôture (sous charge, au repos, sur un compute qui vient de démarrer) ; clôture en 0,45 à 1,8 s ; tous les commits confirmés avant la clôture sont présents dans une branche créée au LSN de clôture.

Conditions :

- **`restart_after_crash=off`** : valeur du manifeste (`compute/manifest.yaml:82`), à ne pas changer.
- **Le correctif de `compute_ctl` (9490e49c2) est nécessaire.** Sans lui, `compute_ctl` relance sync-safekeepers à la sortie de l'ancien Postgres. Cette élection a eu lieu dans le test : passage au terme 5 sur les safekeepers après la clôture. Elle interromprait pendant environ 1 s le compute qui a repris la timeline.
- **Un commit annulé pendant son attente de réplication** est acquitté au client, sans être forcément durable (A3).

### A3. Dernier LSN commité

Le `commit_lsn` d'un safekeeper n'avance qu'à réception du message suivant du proposer (`safekeeper.rs:1255-1281`). Après la mort du compute, il peut donc rester en retard sur ce que le quorum a écrit et sur ce qui a été confirmé aux clients. C'est le cas dans 2 essais sur 5.

Le bon LSN est le `flush_lsn` le plus élevé atteint par une majorité, tel que sync-safekeepers le calcule et le renvoie (`walproposer.c:1139-1146`). Ce LSN n'est lisible au pageserver qu'après sync-safekeepers : le pageserver ingère jusqu'au `commit_lsn`. Il faut donc **clôturer d'abord** (A1), puis brancher au LSN renvoyé.

### B4. Reset du tenant

`detach_ancestor` arrête puis réattache tout le tenant (`detach_ancestor.rs:956-962`, `mgr.rs:2147`). Pendant cette fenêtre, de 120 à 160 ms ici :

- les écritures du parent ne sont pas touchées, car elles passent par les safekeepers ;
- seules les lectures qui manquent le cache attendent le pageserver.

Pire lecture mesurée : 222 ms.

### C4. Valeurs recommandées pour un consommateur CDC

- Un fichier `.snap` est écrit à chaque `xl_running_xacts` décodé, soit environ toutes les 15 s quand il y a de l'activité. Avec `max_snap_files = 10000`, un slot peut donc avoir environ **40 h de retard** avant d'être supprimé. Au-delà, il est supprimé **même si son consommateur est connecté** (SIGTERM au walsender).
- Recommandation : garder les valeurs par défaut, ou monter `max_snap_files` si le consommateur peut s'arrêter plus longtemps. Superviser le retard des slots (`pg_replication_slots`, `pg_ls_logicalsnapdir()`) avec une alerte bien avant la limite.
- Les fichiers `.snap` sont expédiés dans le basebackup : des valeurs très élevées allongent le démarrage du compute.
- `-1` sur les deux limites désactive le moniteur. Après correction, `0` supprime tout slot qui a besoin d'un fichier.
- Après correction, la limite de taille (8000 kB par défaut) s'applique. Avec environ 150 octets par fichier, la limite en nombre est atteinte d'abord.

### F1. Détection de la topologie

```
GET http://<storcon>:1234/status                → 200 (topologie b) ; connexion refusée ou absent (a)
GET http://<storcon>:1234/control/v1/node       → [{"id":1,"availability":"Active","scheduling":"Active",
                                                    "availability_zone_id":"az-1","listen_http_addr":"pageserver1",
                                                    "listen_http_port":9898,"listen_pg_addr":"pageserver1",
                                                    "listen_pg_port":6400,...}, {"id":2,...}]
GET http://<storcon>:1234/control/v1/safekeeper → liste des safekeepers enregistrés
GET http://<storcon>:1234/control/v1/tenant/{t} → {"tenant_id":..., "stripe_size":2048, "policy":{"Attached":0},
                                                    "shards":[{"tenant_shard_id":"<t>-0002","node_attached":1,
                                                               "node_secondary":[],"is_pending_compute_notification":false,...},
                                                              {"tenant_shard_id":"<t>-0102",...}]}
GET http://<storcon>:1234/debug/v1/tenant/{t}/locate → emplacement de chaque shard
GET http://<pageserver>:9898/v1/status          → {"id":1234}  (sans storage controller : aucune route /control)
GET http://<pageserver>:9898/v1/location_config → shards hébergés par ce pageserver
```

Les réponses complètes sont dans `results/test_f1_topology_detection_{a,b}.json`.

### F2. Notifications du storage controller

```
PUT {control_plane_url}/notify-attach
{"tenant_id":"31ff…","preferred_az":"az-2","stripe_size":null,"shards":[{"node_id":1,"shard_number":0}]}

PUT {control_plane_url}/notify-safekeepers
{"tenant_id":"1da2…","timeline_id":"2f09…","generation":2,
 "safekeepers":[{"id":4,"hostname":"safekeeper4"},{"id":1,"hostname":"safekeeper1"},
                {"id":2,"hostname":"safekeeper2"},{"id":3,"hostname":"safekeeper3"}]}
```

- **Transport** : en-tête `Authorization: Bearer` seulement si `--control-plane-jwt-token` est configuré ; timeout de 10 s (`compute_hook.rs`).
- **Réponses** :
  - 2xx : OK ;
  - 429 : nouvel essai après 5 s ;
  - 502, 503, 504 : nouvel essai ;
  - 423 : enregistré comme non appliqué ;
  - 400, 401, 403 : fatal.
- **Reprises mesurées** : pendant une migration à chaud, le storage controller réessaie sans fin. Le pageserver d'origine reste attaché tant que la notification n'a pas réussi (`storage_controller/src/reconciler.rs:713-716`).
- **Côté compute** : le control plane reconstruit la spec (`pageserver_connstring`, `shard_stripe_size`, `safekeeper_connstrings`, `safekeepers_generation`) et l'envoie par `POST /configure` sous la forme `{"spec": …, "compute_ctl_config": {"jwks": …}}`.
  - Changement de pageserver : `neon.pageserver_connstring` est `PGC_SIGHUP` ; les backends se reconnectent.
  - Changement de safekeepers : `neon.safekeepers` passe à `g#<génération>:<liste>`, et chaque nouvelle liste provoque un FATAL puis un redémarrage du walproposer (`walproposer_pg.c:428`). Ce redémarrage coûte environ 1 s de commits par changement.

## Scripts de test et comment les relancer

Les tests sont dans `docker-compose/contract_tests/`. Le README détaille la mise en route et les variables.

```sh
cd docker-compose
CONTRACT_MINIO_DIR=/tmp/minio docker compose -p contract-a -f docker-compose.yml \
    -f contract_tests/docker-compose.host-storage.yml \
    up -d minio minio_create_buckets storage_broker pageserver safekeeper1 safekeeper2 safekeeper3
docker compose -p contract-b -f contract_tests/docker-compose.storcon.yml up -d
python -m pytest -c contract_tests/pytest.ini contract_tests/                  # tout
python -m pytest -c contract_tests/pytest.ini contract_tests/test_c_slots.py -k c5
COMPUTE_IMAGE=<image avec les correctifs> python -m pytest -c contract_tests/pytest.ini contract_tests/test_a_fencing.py
```

| Fichier | Points |
|---|---|
| `test_a_fencing.py`, `fence.py` | A1, A2, A3 |
| `test_b_detach.py` | B1, B2, B3, B4 |
| `test_c_slots.py` | C1 à C6 |
| `test_d_branches.py` | D1 à D4 |
| `test_e_identity.py` | E1, E2 |
| `test_f_storcon.py` | F1 à F4 (topologie b, sauf F4 sur a) |

Tests de régression ajoutés (`test_runner/regress/`, lancés par la CI) :

- `test_wal_acceptor.py::test_fence_timeline` ;
- `test_logical_replication.py::test_obsolete_slot_drop_by_snapdir_size`, `::test_obsolete_slot_drop_zero_snap_files`, `::test_invalidated_slot_survives_restart` ;
- `test_subscriber_branching.py::test_subscriber_branching_all_databases` ;
- `test_storage_controller.py` : assertion sur `valid_until` du bail de LSN.

Tous passent dans le run CI 50899600530 (commit 74024a305).

## Écarts par rapport à Neon amont

Changements de cette branche, absents de Neon amont :

1. **Mode « fence » de sync-safekeepers et refus de reprendre une timeline** après l'élection d'un autre proposer (aff1b3d19). Il n'y avait pas d'opération de clôture en amont.
2. **`compute_ctl` ne relance plus sync-safekeepers après un crash de Postgres** (9490e49c2). En amont, il le fait toujours pour un primaire.
3. **Moniteur de slots logiques** (b8ff047d4) : la limite de taille fonctionne et `max_snap_files=0` n'est plus un accès hors tableau. En amont, la limite de taille n'avait aucun effet.
4. **Persistance des slots invalidés** (cadf9380a, sous-module PG17 `REL_17_STABLE_neon_persist_invalidated_slots`). En amont, un slot `lost` redevient valide au redémarrage.
5. **`drop_subscriptions_before_start` sur toutes les bases** (249bcd800). En amont, seules les bases de la spec sont traitées, et jamais `postgres`.
6. **Bail de LSN via le storage controller** : la réponse contient `valid_until` (3806d0be7). En amont, elle vaut `null`.

Écarts de déploiement constatés, déjà présents avant ces travaux :

- **Seul PostgreSQL 17 est construit et testé** par la CI. Les correctifs Postgres (point 4) ne concernent que v17 ; il faudra les reporter en v18 et v19.
- **Le `docker-compose.yml` du dépôt tourne sans storage controller** (`control_plane_emergency_mode`). La validation des générations n'aboutit jamais (`/validate` en échec permanent). Conséquences :
  - `remote_consistent_lsn_visible` reste à 0/0 ;
  - **les safekeepers ne purgent jamais leur WAL local** ;
  - **les suppressions dans le stockage objet ne sont jamais exécutées** (GC, compaction).

  Cette topologie convient aux tests, pas à un déploiement durable.
- **Le JWKS du `docker-compose.yml` n'est pas du base64 valide** (« Invalid padding »). Les routes authentifiées de `compute_ctl`, dont `/configure` et `/terminate`, y répondent donc 401. Les tests génèrent leur propre clé.

## Risques I0 restants

1. **Migration de safekeepers** : chaque nouvelle liste `neon.safekeepers` fait redémarrer le walproposer, avec un `bgw_restart_time` de 1 s. Une migration envoie deux nouvelles listes (configuration conjointe, puis finale) : pause de commits mesurée à **1,26 s**. Voir Exigences non satisfaites, n° 1.
2. **`term_bump` ou élection concurrente** sur une timeline vivante : pause d'environ 1 s (1 042 ms mesurés). À n'utiliser que pour clôturer, jamais sur une timeline qu'on veut garder en service.
3. **`detach_ancestor` sur un gros tenant** : le reset arrête puis réattache toutes les timelines du tenant. Mesuré à 120 à 160 ms sur un petit tenant, mais ce temps croît avec le nombre de timelines et de couches. Les lectures du parent qui manquent le cache attendent pendant ce temps. À mesurer sur un tenant de taille réelle avant de compter dessus.
4. **Moniteur de slots** : un consommateur CDC connecté mais en retard au-delà de la limite voit son slot supprimé et sa connexion coupée (SIGTERM). Ce n'est pas une pause du parent, mais c'est une perte de flux.
5. **Arrêt d'un pod** : sur SIGTERM, `compute_ctl` sort immédiatement (`compute_tools/src/bin/compute_ctl.rs:362-366`, `exit(1)`). Postgres est tué sans checkpoint, ce qui équivaut à un crash : pas de sync-safekeepers, et `confirmed_flush` des slots éventuellement perdu (C3). Le control plane doit appeler `POST /terminate` avant de supprimer un compute.
6. **`/configure` accepte en silence un autre `timeline_id`** : le compute ne change pas de timeline, mais sa spec mémorisée ne correspond plus à ce qu'il sert. Le control plane ne doit jamais s'en servir pour changer de timeline.

## Exigences non satisfaites, correction proposée et coût

1. **I0 pendant une migration de safekeepers (F2).** Pause de 1,26 s, au-delà de 1 s.
   - **Correction proposée** : appliquer un changement de `neon.safekeepers` dans le walproposer en cours, sans FATAL : fermer les connexions, reconstruire l'état avec la nouvelle liste, relancer l'élection en quelques dizaines de ms. L'élection en mode conjoint est déjà gérée par le protocole.
   - **Coût** : 3 à 5 jours, tests de simulation (`libs/walproposer`) et de régression (`test_safekeeper_migration.py`) compris.
   - **À court terme** : le control plane peut planifier ces migrations hors des périodes sensibles. Baisser `bgw_restart_time` n'est pas une option : cela ferait boucler deux computes concurrents l'un contre l'autre.
2. **Commit annulé acquitté mais non durable (A3, condition de A1).** Un `pg_cancel_backend` pendant l'attente de réplication renvoie un succès avec un WARNING, et la ligne peut manquer après la clôture.
   - **Correction proposée** : dans le fork PostgreSQL, quand `synchronous_standby_names = 'walproposer'`, transformer cette annulation en FATAL (fin de session) plutôt qu'en WARNING. Le client verrait alors une erreur et devrait vérifier l'issue de sa transaction.
   - **Coût** : 1 à 2 jours pour v17 (patch `syncrep.c`, test de régression), puis autant par version majeure.
   - **Sans correctif** : les clients doivent traiter ce WARNING comme un échec.
3. **Déploiement sans storage controller (C1).** Le WAL des safekeepers et le stockage objet ne sont jamais purgés.
   - **Correction proposée** : déployer un storage controller ; la topologie b le fait, sans développement.
   - **Alternative** : une option du pageserver qui valide localement les générations quand il est seul (`control_plane_emergency_mode`). Coût : environ 2 jours, mais cela affaiblit une protection contre le split-brain des pageservers. Non recommandé.
