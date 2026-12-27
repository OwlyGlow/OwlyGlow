# Réponses aux questions du control plane

Ce document répond, point par point, aux questions d'un control plane qui crée des branches, clone un cluster CDC branché en réplication logique et peut promouvoir une branche en production. Chaque réponse s'appuie sur un test reproductible (`docker-compose/contract_tests/`) et sur la ligne de code qui explique le comportement observé.

- **Version testée** :
  - première campagne : `origin/main` ffbb386d1, PostgreSQL 17.12, images `ghcr.io/owlyglow/neon:latest` et `compute-node-v17:latest` construites à partir de ce commit ;
  - seconde campagne : images publiées `1.0.0` (commit ae6ec3348, puis c69c542f8), puis `1.0.1` (commit 9371e20d7, correctif du slot du walproposer), PostgreSQL 17.12 et 18 ; voir § Seconde campagne.
- **Corrections de la première campagne** : six correctifs, les tests de contrat, deux correctifs de la CI et ce document, sur la branche `test/control-plane-contract`. Ils sont **fusionnés dans `main` et publiés en 1.0.0**.
- **Validation CI de la première campagne** : run 50899600530 sur 74024a305, vert dès la première tentative. Les 8 jobs de tests de régression (x64 et arm64, avec et sans LFC) passent, y compris les tests ajoutés listés plus bas.
- **Déploiements** : uniquement des déploiements de test, jamais la production.
  - Topologie **a** : `docker-compose.yml` du dépôt, avec un pageserver sans storage controller (`control_plane_emergency_mode`) et 3 safekeepers.
  - Topologie **b** : `docker-compose/contract_tests/docker-compose.storcon.yml`, avec un storage controller, 2 pageservers et 4 safekeepers. Les tests y jouent le control plane : ils reçoivent `notify-attach`/`notify-safekeepers` et relaient chaque changement au compute par `POST /configure`.
- **Écrivain continu** : une boucle de courtes transactions `INSERT` en autocommit qui enregistre la latence de chaque commit (`harness.py`, classe `Writer`). Le critère **I0** est : aucune erreur, et aucun commit au-delà de 1 s pendant l'opération.
- **Mesures** : elles sont dans `docker-compose/contract_tests/results/<test>.json`. Le sous-dossier `results/patched/` contient les mêmes tests A1 rejoués avec une image dont seul `neon.so` porte le correctif du walproposer.

Les références de code de la première campagne renvoient à ffbb386d1, sauf mention « après correction » ; celles de la seconde campagne renvoient à ae6ec3348.

## Seconde campagne : publication et correctifs complémentaires

Cette section fait le point sur la seconde demande : publier les correctifs (point 1), ne plus acquitter un commit annulé (point 2), protéger les champs de stockage de la spec (point 3) et migrer les safekeepers sous 1 s (point 4). Les sections suivantes décrivent la première campagne ; la synthèse et les listes de risques renvoient ici quand un point a changé. La synthèse destinée au control plane est à la fin du document.

| Point | État | Branche, commit | CI |
|---|---|---|---|
| 1. Fusion, sous-module, images, rejeu | **Fait.** Le premier rejeu a trouvé un bogue en topologie b (D3) ; corrigé, fusionné, 1.0.0 reconstruite avec et rejouée ; puis 1.0.0 reconstruite une troisième fois avec le point 2 | `main` = `v1.0.0` = c69c542f8 (constructions précédentes de 1.0.0 : ae6ec3348, puis 7cba7c734) ; correctif D3 : 6ae1539a4 | Publication 51610173905 (2ᵉ tentative, après un runner sans DNS) réussie. Build and Test 51610166623 sur `main` : rouge sur le benchmark `test_compaction_l0_memory` (seuil mémoire) et sur le rapport Allure (API Adoptium hors ligne), sans lien avec les correctifs ; la régression et les tests de contrat v17 et v18 étaient verts sur la même arborescence (51539674106). Rejeu final : 22 sur 22 |
| 2. Commit annulé | **Fait, fusionné et publié dans 1.0.0, en v17 et v18** | v17 : e29c849bc, e5e64d241, 18293d8a1 ; v18 : c69c542f8 ; fork PostgreSQL 45d48b394 (v17) et 21c2f3688 (v18) | Build and Test 51539674106 vert sur c69c542f8 (régression v17 et v18, tests de contrat v17 et v18) ; sur 18293d8a1 seul, un job rouge, `test-images (arm64, v17)`, par une course du script de test, sans lien avec le correctif (corrigée sur `ci/ext-upgrade-branch-lsn`) |
| 3. Champs de la spec, `/configure` | **Fait, non fusionné** | `ci/compute-spec-guards` 561f6f1cc (rebasé sur 7cba7c734) | Build and Test et régression debug verts ; macOS : construction et contrôle des avertissements réussis, job arrêté par la limite d'une heure pendant la sauvegarde du cache |
| 4. Migration de safekeepers sous 1 s | **Non fait : conception chiffrée** (6 à 9 jours, risque moyen à élevé) | — | — |
| Slot du walproposer (risque 7, trouvé pendant ce travail) | **Fait, fusionné et publié dans 1.0.1, en v17 et v18** | `main` = `v1.0.1` = 9371e20d7 ; fork PostgreSQL 0cfea42e0 (v17) et 5c663aa2e (v18) ; test retourné : `ci/walproposer-slot-test` 56467e1c9, non fusionné | Publication 52085872658 réussie. Build and Test 52085869581 vert sur 9371e20d7 (`main`) ; « Extra platform builds » 52085869496 : tout vert sauf le job macOS, annulé par la limite d'une heure. Branche du test, rebasée sur `main` (bb82a8f10) : Build and Test 52085926318 et « Extra platform builds » 52085926228 entièrement verts. Rejeu final sur 1.0.1 : 37 tests de contrat sur 37 en v17 comme en v18 |

Le point 2 est dans `main` et dans 1.0.0 : le responsable du dépôt a décidé de le porter en v18 et de le publier dans 1.0.0 ; `main` a avancé de 7cba7c734 à c69c542f8 (les trois commits de `pg17/unconfirmed-commit`, puis le port v18), et le tag `v1.0.0` a été déplacé sur c69c542f8. Le point 3 n'est pas dans `main` et aucune image publiée ne le contient : rebasé sur 7cba7c734 (`ci/compute-spec-guards` 561f6f1cc), il attend l'accord du responsable du dépôt et une CI entièrement verte. Aucune PR n'a pu être ouverte depuis l'environnement de travail (pas d'outil ni de jeton pour l'API GitHub) : chaque sujet est une branche poussée, validée par la CI sur son commit exact.

### Point 1 : correctifs fusionnés et images publiées

- **Fusion** : `main` = `v1.0.0` = ae6ec3348. Ce commit contient la fusion sans avance rapide 800b060a3 de `test/control-plane-contract` (3c3e50a90 : les six correctifs, les tests de contrat, les correctifs de la CI et ce document), le support de PostgreSQL 18, les labels d'image et deux correctifs de tests. Seule `test/control-plane-contract` a été fusionnée ; `ci/control-plane-contract` n'en est qu'un sous-ensemble. `main` avait avancé : la fusion a été faite sur sa nouvelle tête (f7070ce38) et toute la CI rejouée sur le commit fusionné, verte, avant l'avance rapide de `main`.
- **Tag `v1.0.0` déplacé** : après le rejeu, le correctif D3 (6ae1539a4) a été fusionné, avec deux changements de CI, dans 7cba7c734, et le tag `v1.0.0` déplacé sur ce commit. La nouvelle construction remplace la première sous les mêmes tags `1.0.0` et `latest`. Le tag a ensuite été déplacé **une seconde fois**, sur c69c542f8 (correctif du point 2 en v17 et v18), et les images 1.0.0 et `latest` reconstruites. **Le tag `1.0.0` n'est donc pas resté immuable** : il faut désigner chaque construction par son empreinte ou par son commit, et toute machine qui a tiré `1.0.0` avant la dernière publication doit la tirer à nouveau. Le correctif suivant a été publié sous un nouveau tag, `1.0.1`, sans déplacer `1.0.0`. Jusqu'à 9371e20d7, la CI Build and Test sur `main` réécrivait `neon:latest` et `compute-node-v17:latest` avec des images de CI ; corrigé par c163975c7, vérifié après le Build and Test de `main` sur 9371e20d7.
- **Sous-module v17** : `vendor/postgres-v17` = e3cce7ee5 (« Persist logical slots invalidated for removed WAL »). Ce commit est désormais la tête de la branche stable v17 du fork, `REL_17_STABLE_neon_17.12` (avance rapide depuis e6bded1d0, sans réécriture) ; vérifié par `git merge-base --is-ancestor` après un `fetch` du fork. La branche `REL_17_STABLE_neon_persist_invalidated_slots` est conservée. Depuis c69c542f8, `vendor/postgres-v17` = 45d48b394 (point 2), tête de `REL_17_STABLE_neon_17.12` après une nouvelle avance rapide, et `vendor/postgres-v18` = 21c2f3688, tête de `REL_18_STABLE_neon_18.7` (avance rapide également).
- **Images publiées**, index multi-architecture amd64 + arm64 :

  Construction en vigueur, **1.0.1** (run de publication 52085872658, commit 9371e20d7 : tout 1.0.0, plus le correctif du slot du walproposer en v17 et v18 ; sous-modules `vendor/postgres-v17` = 0cfea42e0, `vendor/postgres-v18` = 5c663aa2e) :

  | Image | Tags | Empreinte de l'index | `org.opencontainers.image.revision` |
  |---|---|---|---|
  | `ghcr.io/owlyglow/neon` | `1.0.1`, `latest` | `sha256:25d8523aa5101f5df81a46023a24760ec947b9bdf5ac0907c9e72d448d9e3352` | 9371e20d7a3458eec831bbc7b33eab944b1e9828 |
  | `ghcr.io/owlyglow/compute-node-v17` | `1.0.1`, `latest` | `sha256:16690ba24faeced0ba9a9e34a2a7c69636996901736e12875553656bde765546` | 9371e20d7a3458eec831bbc7b33eab944b1e9828 |
  | `ghcr.io/owlyglow/compute-node-v18` | `1.0.1`, `latest` | `sha256:94473f3aeeb1b4a3a8bb0735d1c0594910f90900d0df748cb959d0e656211a64` | 9371e20d7a3458eec831bbc7b33eab944b1e9828 |

  Labels relus sur l'image arm64 tirée par empreinte (`version` = `1.0.1`) ; `1.0.1` et `latest` désignaient ces trois index sur le registre, y compris après le Build and Test de `main` sur 9371e20d7 : depuis c163975c7 (dans `main`), seule une publication déplace `latest` sur GHCR, plus la CI de `main`.

  Construction 1.0.0, remplacée par 1.0.1 (run de publication 51610173905, commit c69c542f8 : correctifs D3 et point 2, en v17 et v18 ; le tag `1.0.0` désigne toujours ces images) :

  | Image | Tags | Empreinte de l'index | `org.opencontainers.image.revision` |
  |---|---|---|---|
  | `ghcr.io/owlyglow/neon` | `1.0.0`, `latest` | `sha256:8956212de558545ec6c05fd1e8001a53064db7fdba54f79d984308314cedf5ef` | c69c542f865d49a35e15fa3dd906337f6ad3a447 |
  | `ghcr.io/owlyglow/compute-node-v17` | `1.0.0`, `latest` | `sha256:4fde8ab3c13855c9de8c48a69f4261543bdda4414205dd518951c1b812f30c09` | c69c542f865d49a35e15fa3dd906337f6ad3a447 |
  | `ghcr.io/owlyglow/compute-node-v18` | `1.0.0`, `latest` | `sha256:3e1b82913b2494640d783062fb9b9130d03dba6cddf376d084836426fd4b6c13` | c69c542f865d49a35e15fa3dd906337f6ad3a447 |

  Empreintes et labels relus sans authentification pour amd64 et arm64 (`version` = `1.0.0`) ; `1.0.0` et `latest` désignaient ces trois index au moment de la vérification (`latest` désigne désormais 1.0.1). Sur l'image arm64 tirée par empreinte, `pageserver --version` renvoie `git-env:c69c542f865d49a35e15fa3dd906337f6ad3a447`.

  Deuxième construction, remplacée (run de publication 51462610103, commit 7cba7c734, correctif D3 inclus, sans le point 2) :

  | Image | Tags | Empreinte de l'index | `org.opencontainers.image.revision` |
  |---|---|---|---|
  | `ghcr.io/owlyglow/neon` | `1.0.0`, `latest` | `sha256:74223a06d398e12784aabaf4ff5b47aca00bb7579e1c53aeefa9ebe37379eaa3` | 7cba7c734ee3fe16e3f887d8d9e70e67380a9a64 |
  | `ghcr.io/owlyglow/compute-node-v17` | `1.0.0`, `latest` | `sha256:f428921689bf2ff90a69a43e3f1f80ac413e5531d49c8002673c6918676ad72c` | 7cba7c734ee3fe16e3f887d8d9e70e67380a9a64 |
  | `ghcr.io/owlyglow/compute-node-v18` | `1.0.0`, `latest` | `sha256:015b6d08f0766825dfe123899e861f0e7ac37f0dab2b77725215ed094cb2b24c` | 7cba7c734ee3fe16e3f887d8d9e70e67380a9a64 |

  Empreintes et labels relus sans authentification pour amd64 et arm64 (`version` = `1.0.0`). Sur l'image arm64 tirée par empreinte, `pageserver --version` renvoie aussi `git-env:7cba7c734ee3fe16e3f887d8d9e70e67380a9a64`.

  Première construction, remplacée (run de publication 51331123372, commit ae6ec3348, contient le bogue D3) :

  | Image | Tag (à l'époque) | Empreinte de l'index | `org.opencontainers.image.revision` |
  |---|---|---|---|
  | `ghcr.io/owlyglow/neon` | `1.0.0` | `sha256:216c52b90d5d618099274a781a764b7c507d512f6e5c552415c3223bf965c767` | ae6ec3348a52478345a0134d72d15af1a04b9f2c |
  | `ghcr.io/owlyglow/compute-node-v17` | `1.0.0` | `sha256:dbf3d8f41d5eebd4da6ca7832d80755a9662c164928f4a9d4a5f0bffa70aecd6` | ae6ec3348a52478345a0134d72d15af1a04b9f2c |
  | `ghcr.io/owlyglow/compute-node-v18` | `1.0.0` | `sha256:c3eca7a0f232928ec02069027e25885cffc617a12061a9a461519ad6ae5e35e5` | ae6ec3348a52478345a0134d72d15af1a04b9f2c |

  Empreintes et labels relus sans authentification, pour les deux architectures (`version` = `1.0.0`).
- **SHA lisible sans démarrer l'image** : le workflow de publication pose les labels `org.opencontainers.image.revision` (SHA du commit), `.version` et `.source` sur chaque image, et les mêmes annotations sur l'index multi-architecture. Le smoke test de publication échoue si le label ne correspond pas au commit construit. Lecture :

  ```sh
  docker buildx imagetools inspect ghcr.io/owlyglow/neon:<tag> --format '{{ json .Image }}' \
    | jq -r 'to_entries[] | "\(.key) \(.value.config.Labels["org.opencontainers.image.revision"])"'
  ```

  Les images 1.0.0-rc.3 et antérieures n'ont pas ce label.
- **Tests de contrat rejoués sur les images publiées** de la première construction (empreintes ci-dessus), en topologies a et b, avec `compute-node-v17` puis `compute-node-v18` (stockage `neon`). Pour la topologie b, le harnais enregistre maintenant les safekeepers auprès du storage controller, qui place lui-même chaque nouvelle timeline sur 3 des 4 safekeepers avec une génération (par exemple `g#1:safekeeper4,safekeeper1,safekeeper2`) ; le compute et la clôture utilisent cette liste. Résultats dans `results/1.0.0-ae6ec33-v17/` et `results/1.0.0-ae6ec33-v18/`.

  | Vérification | Test | a, v17 | b, v17 | a, v18 | b, v18 |
  |---|---|---|---|---|---|
  | Clôture sous charge | `test_a1_fence_timeline[busy]` | OK | OK | OK | OK |
  | Clôture au repos | `test_a1_fence_timeline[idle]` | OK | OK | OK | OK |
  | Clôture d'un compute qui vient de démarrer | `test_a1_fence_timeline[pristine]` | OK | OK | OK | OK |
  | Souscriptions héritées, toutes les bases | `test_c5_drop_subscriptions_before_start` | OK | OK | OK | OK |
  | Slot invalidé après redémarrage | `test_c2_max_slot_wal_keep_size` | OK | OK | OK | OK |
  | Bail de LSN, branche au LSN protégé | `test_d3_protect_lsn` | OK | **échec** | OK | **échec** |

  - *Clôture* : 0 commit confirmé après la clôture et 0 commit confirmé absent de la branche créée au LSN de clôture, dans les 12 cas. Durée de la clôture : 1,2 à 2,7 s. Commits confirmés avant la clôture, sous charge : 346 à 2 822 selon le cas. L'ancien Postgres s'arrête (PANIC « collected propTermStartLsn … but basebackup LSN … »), son conteneur aussi.
  - *C5* : sans aucune base dans la spec comme avec `appdb` seule, la branche n'a plus aucune souscription, ni dans `appdb` ni dans `postgres`. Les slots `sub_app` et `sub_pg` du publisher sont conservés. Après l'arrêt et le redémarrage du parent, celui-ci a les 70 lignes du publisher dans les deux bases : aucune perte. La branche hérite bien des 10 lignes présentes au point de branchement.
  - *C2* : avec `max_slot_wal_keep_size = 32MB`, le slot passe `lost` (`wal_removed`), et le reste après `docker restart` puis dans un nouveau conteneur. Son décodage reste refusé : « can no longer get changes from replication slot » (v17), « can no longer access replication slot » (v18).
  - *D3, topologie a* : bail de 30 s via le pageserver, réponse `{"valid_until": …}`. La branche au LSN protégé contient ses 20 000 lignes. Une branche à un LSN non protégé est refusée (406, « less than latest GC cutoff »), un bail demandé trop tard aussi (500). Via le storage controller (topologie b, après correctif), ces deux refus arrivent en **409** (« Conflict: … 406 Not Acceptable »).
  - *D3, topologie b : bogue trouvé.* Le bail passe par le storage controller et la branche au LSN protégé est créée, mais **aucun compute primaire ne démarre dessus** : `failed to get basebackup@<LSN de la branche>: invalid basebackup lsn`, sur v17 comme sur v18. Détails et correctif ci-dessous.

- **Correctif D3** (branche `ci/branch-at-leased-lsn`, 6ae1539a4) :
  - *Cause* : une nouvelle branche hérite du `applied_gc_cutoff_lsn` de son parent (`pageserver/src/tenant.rs`, `branch_timeline_impl`). Le bail permet de brancher sous ce cutoff ; la branche a alors un cutoff supérieur à son propre LSN de départ. En topologie b, le storage controller crée la timeline sur les safekeepers à ce LSN de départ ; `compute_ctl` demande donc un basebackup exactement à ce LSN (`safekeepers synced at LSN …`), que `check_lsn_is_in_scope` refuse. En topologie a, les safekeepers n'ont pas la timeline : le compute demande le dernier LSN, qui n'est pas contrôlé.
  - *Correction* : le cutoff hérité est plafonné au LSN de départ de la branche. La branche n'a aucune donnée propre sous ce LSN, et le parent conserve le point de branchement pour elle ; les lectures sous le point de branchement restent refusées. La création de branche tient le verrou de GC du parent : aucun GC ne passe entre le contrôle du bail et la création.
  - *Test de régression* : `test_runner/regress/test_branch_at_lease.py::test_primary_on_branch_at_leased_lsn` (bail via le storage controller, GC au-delà du LSN protégé, branche à ce LSN, démarrage d'un primaire, lecture et écriture). Il échoue sans le correctif : le primaire ne démarre pas.
  - *Branches déjà créées en 1.0.0* : le cutoff est enregistré dans leurs métadonnées ; le correctif ne les répare pas. Une branche créée à un LSN protégé seulement par un bail, et dont le primaire ne démarre pas, doit être recréée avec une version corrigée.
  - *CI* : Build and Test 51376147315 vert sur 6ae1539a4, y compris le nouveau test. « Extra platform builds » 51376146785 : tous les jobs verts sauf la construction macOS, annulée trois fois faute de runner.
  - *Mesure après correctif* : image CI `ghcr.io/owlyglow/neon:51376147315` (index `sha256:f593d2c3870e864e974c768e895ee3f930bc396e4f2f28a45c91a74a0712b19b`, `pageserver --version` : 6ae1539a4), computes 1.0.0 épinglés par empreinte, v17 et v18. `test_d_branches.py` passe entièrement (D1, D2, D4 en a ; D3 en a et b) : en topologie b, le bail passe par le storage controller (`valid_until` renvoyé), la branche au LSN protégé est créée et un primaire y démarre et lit ses 20 000 lignes. Résultats dans `results/d3fix-v17/` et `results/d3fix-v18/`. Les latences de D1 de ce rejeu ne sont pas significatives : les deux topologies tournaient sur le même poste, et même la référence sans opération dépassait 100 ms au p50.

- **Rejeu final sur 1.0.1** (9371e20d7, empreintes du premier tableau) : toute la suite de contrat, comme la CI la lance, depuis la branche `ci/walproposer-slot-test` (`main` + tests de contrat, dont `test_c2_walproposer_slot_kept`). Stockage `neon@sha256:25d8523a…` pour les 13 conteneurs Neon des deux topologies (identifiant d'image vérifié sur chacun), compute `compute-node-v17@sha256:16690ba2…` puis `compute-node-v18@sha256:94473f3a…`, déploiements recréés à neuf pour chaque version. **37 tests sur 37 dans chaque version** (v17 : 38 min 11 s ; v18 : 33 min 38 s), aucun ignoré. Puis 3 passages de plus de `test_c2_walproposer_slot_kept` par version : 3 sur 3 dans chaque version. Résultats dans `results/1.0.1-9371e20-v17/` et `results/1.0.1-9371e20-v18/`.
  - *Clôture* (a et b ; occupée, au repos, compute neuf) : 0 commit confirmé après la clôture, 0 commit confirmé absent de la branche créée au LSN de clôture, 0 avertissement SyncRep, dans les 12 cas. Durée de la clôture : 0,36 à 5,49 s, plus que lors du rejeu ciblé de 1.0.0 (0,31 à 1,39 s) : la plus longue en v17, topologie b, sous charge, pendant la suite complète, les deux topologies tournant sur le même poste. Cause non analysée ; la clôture n'est pas une opération soumise à I0 (elle arrête les écritures de la timeline), et la sûreté est la même dans tous les cas. Commits confirmés avant la clôture, sous charge : 1 938 (a) et 141 (b) en v17, 18 (a) et 1 954 (b) en v18 ; les chiffres bas sont le même effet de charge du poste que celui décrit au rejeu de la deuxième construction.
  - *A3 (point 2)* : bloqué après 2 s, puis `pg_cancel_backend` : WARNING « canceling the wait for the safekeepers and terminating connection due to user request » et erreur de connexion après 2,02 s, 0 ligne après clôture et redémarrage, en v17 comme en v18.
  - *C2* : `c2_slot` passe `lost` (`wal_removed`) et le reste après `docker restart`, en a comme en b ; `pg_wal` = 64 Mio. La limite s'applique donc toujours aux slots des consommateurs.
  - *Slot du walproposer* (`test_c2_walproposer_slot_kept`, 4 passages par version) : safekeepers coupés, 64 Mio de WAL écrits avec `max_slot_wal_keep_size = 32MB` ; `wal_proposer_slot` reste `reserved`, sans `invalidation_reason` ; `pg_wal` = 80 Mio pendant le retard des safekeepers (au-delà de la limite : c'est la contrepartie du correctif), 64 Mio après rattrapage et checkpoint. Au retour des safekeepers, le commit suivant réussit en 0,00 à 0,13 s et le LSN commité par les safekeepers atteint celui du compute. Aucun PANIC, aucun arrêt de Postgres, aucune ligne sur `wal_proposer_slot` dans le journal du compute.

- **Rejeu final de 1.0.0, sur la construction de c69c542f8** (empreintes du deuxième tableau) : stockage `neon@sha256:8956212d…` pour les 13 conteneurs des deux topologies (identifiant d'image vérifié sur chacun), compute `compute-node-v17@sha256:4fde8ab3…` puis `compute-node-v18@sha256:3e1b8291…`, déploiements recréés à neuf pour chaque version. Les 11 tests passent dans chaque version, 22 sur 22 (v17 : 7 min 06 s ; v18 : 7 min 15 s). D1, D2, D4 et D3 n'ont pas été rejoués sur cette construction : ils l'ont été sur la deuxième (ci-dessous), et c69c542f8 n'a changé depuis que l'attente des safekeepers dans Postgres et des tests. Résultats dans `results/1.0.0-c69c542-v17/` et `results/1.0.0-c69c542-v18/`.

  | Vérification | Test | a, v17 | b, v17 | a, v18 | b, v18 |
  |---|---|---|---|---|---|
  | Clôture sous charge | `test_a1_fence_timeline[busy]` | OK | OK | OK | OK |
  | Clôture au repos | `test_a1_fence_timeline[idle]` | OK | OK | OK | OK |
  | Clôture d'un compute qui vient de démarrer | `test_a1_fence_timeline[pristine]` | OK | OK | OK | OK |
  | Commit annulé pendant l'attente des safekeepers (point 2) | `test_a3_cancelled_commit_is_acknowledged` | OK | — | OK | — |
  | Slot invalidé après redémarrage | `test_c2_max_slot_wal_keep_size` | OK | OK | OK | OK |
  | Souscriptions héritées, toutes les bases | `test_c5_drop_subscriptions_before_start` | OK | OK | OK | OK |

  - *Clôture* : 0 commit confirmé après la clôture, 0 commit confirmé absent de la branche créée au LSN de clôture, 0 avertissement SyncRep, dans les 12 cas. Durée de la clôture : 0,31 à 1,39 s. Commits confirmés avant la clôture, sous charge : 2 684 (a) et 2 625 (b) en v17, 48 (a) et 2 730 (b) en v18 ; le chiffre bas de v18 en a est le même effet d'ordre d'exécution que ci-dessous (premier cas lancé juste après la session v17). En topologie b, la clôture atteint les 3 safekeepers de la timeline ([1, 2, 3] ou [1, 3, 4]).
  - *A3 (point 2)* : safekeepers coupés du réseau, le COMMIT attend leur confirmation ; il est toujours bloqué après 2 s, puis `pg_cancel_backend`. Le client reçoit aussitôt le WARNING « canceling the wait for the safekeepers and terminating connection due to user request » et une erreur de connexion (« server closed the connection unexpectedly »), jamais un succès (2,0 s au total). Après clôture et redémarrage sur un nouveau compute, la ligne est absente (0 ligne), en v17 comme en v18.
  - *C2* : le slot passe de `reserved` à `lost` (`wal_removed`) et le reste après `docker restart` (le test attend qu'une majorité de safekeepers ait reçu le WAL avant cet arrêt brutal), en a comme en b.
  - *C5* : aucune souscription sur la branche, ni dans `appdb` ni dans `postgres`, aucune erreur de worker ; slots du publisher conservés.


- **Rejeu sur la deuxième construction** (7cba7c734, empreintes du tableau ci-dessus) : stockage `neon@sha256:74223a06…` pour les 13 conteneurs des deux topologies (identifiant d'image vérifié sur chacun), compute `compute-node-v17@sha256:f4289216…` puis `compute-node-v18@sha256:015b6d08…`. Les 15 tests passent dans chaque version (v17 : 14 min 34 s ; v18 : 14 min 25 s). Résultats dans `results/1.0.0-7cba7c7-v17/` et `results/1.0.0-7cba7c7-v18/`.

  | Vérification | Test | a, v17 | b, v17 | a, v18 | b, v18 |
  |---|---|---|---|---|---|
  | Clôture sous charge | `test_a1_fence_timeline[busy]` | OK | OK | OK | OK |
  | Clôture au repos | `test_a1_fence_timeline[idle]` | OK | OK | OK | OK |
  | Clôture d'un compute qui vient de démarrer | `test_a1_fence_timeline[pristine]` | OK | OK | OK | OK |
  | Souscriptions héritées, toutes les bases | `test_c5_drop_subscriptions_before_start` | OK | OK | OK | OK |
  | Slot invalidé après redémarrage | `test_c2_max_slot_wal_keep_size` | OK | OK | OK | OK |
  | Bail de LSN, branche au LSN protégé | `test_d3_protect_lsn` | OK | OK | OK | OK |
  | Branche sous charge | `test_d1_branch_under_load` | OK | — | OK | — |
  | Branche à un LSN pas encore ingéré | `test_d2_branch_lsn_not_yet_at_pageserver` | OK | — | OK | — |
  | Suppression et archivage | `test_d4_delete_parent_and_archival` | OK | — | OK | — |

  - *Clôture* : 0 commit confirmé après la clôture, 0 commit confirmé absent de la branche créée au LSN de clôture, dans les 12 cas. Durée de la clôture : 0,32 à 0,93 s. Commits confirmés avant la clôture, sous charge : 2 515 (a) et 2 666 (b) en v17, 66 (a) et 2 566 (b) en v18. Le chiffre bas de v18 en a ne vient ni de v18 ni de la topologie : ce cas est le premier lancé juste après toute la session v17 sur les mêmes déploiements, qui ont encore du WAL à ingérer, archiver et compacter, et l'écrivain ne tourne que 3 s avant la clôture. Vérifié sur les images CI du port : 96 commits juste après une session v17, 2 689 après 180 s de calme ; un écrivain seul fait 2 700 à 2 900 commits dans ses 3 premières secondes en v18, topologie a. La sûreté (0 commit après la clôture, 0 absent) est la même dans tous les cas. En topologie b, `neon.safekeepers` vaut `g#1:…` et la clôture atteint les 3 safekeepers de la timeline (par exemple [1, 3, 4] ou [2, 3, 4]).
  - *C2* : avec `max_slot_wal_keep_size = 32MB`, le slot passe de `reserved` à `lost` (`wal_removed`) après 48 Mio de WAL, et le reste après redémarrage et dans un nouveau conteneur, en a comme en b.
  - *C5* : aucune souscription sur la branche, ni dans `appdb` ni dans `postgres` ; slots du publisher conservés ; 10 lignes par base sur la branche (point de branchement), 15 sur le parent.
  - *C2 en CI, explication d'un échec* : sur la branche de ce document (run 51530983154, v18, topologie a), le test renforcé a échoué une fois : après `docker restart`, le slot était revenu valide, avec son ancien `restart_lsn`. Le journal de la CI montre que l'invalidation avait bien eu lieu (`restart_lsn` nul, `invalidation_reason = wal_removed`) ; mais les trois safekeepers ont perdu la connexion au compute avec un `flush_lsn` égal à la fin des 48 Mio de WAL du test, avant l'enregistrement du slot invalidé, qui n'a jamais quitté le compute. Le nouveau basebackup a été pris à ce LSN, avec l'ancien état du slot. Cause : `docker restart` est un arrêt brutal (voir « Arrêt d'un compute »), lancé environ 0,5 s après la fin de l'écriture. Ce n'est ni un défaut du correctif C2 ni un défaut propre à v18 : aucun commit acquitté n'a été perdu, et seul un état écrit sans attente l'a été. Le test attend désormais qu'une majorité de safekeepers ait reçu le WAL du compute (`pg_current_wal_flush_lsn()`) avant le redémarrage, et garde la même assertion. Le même échec s'est reproduit en local avec l'ancien test (§ Point 2, rejeu du port) ; avec le test corrigé : 8 passages sur 8.
  - *C2 en CI, second échec : le slot du walproposer* : après le rebasage de ce document sur c69c542f8, la même attente a expiré en CI, en v17 et v18, en topologie a comme b (runs 51669647708 et 51704114916), jamais en local. Les positions relevées montrent la cause : safekeepers à `flush_lsn` 0/3FF36D8 et `commit_lsn` 0/1FAA478, compute à 0/45F82A8, sans progression pendant 60 s. Le test écrit son WAL en messages non transactionnels, que rien ne fait attendre ; sur les runners de la CI, les safekeepers ont pris plus de 32 Mo de retard, et le checkpoint a invalidé **le slot du walproposer lui-même** (`wal_proposer_slot`, slot physique soumis à `max_slot_wal_keep_size` comme les autres) et supprimé du WAL qu'ils n'avaient pas reçu. Le walproposer ne peut plus le leur envoyer : ils ne rattrapent jamais le compute. Reproduit en local en coupant les safekeepers du réseau (v17 et v18, images CI de c69c542f8) : slot `lost` (`wal_removed`), safekeepers figés, un commit suivant reste bloqué 30 s et jusqu'à l'arrêt du compute ; en v18, le walproposer échoue chaque seconde (« can no longer access replication slot "wal_proposer_slot" »). Ce n'est pas lié au point 2 ; c'est un défaut existant, que le rejeu sur 1.0.0 n'a pas vu parce que les safekeepers locaux suivent le rythme. Il est décrit au risque 7 et enregistré par un nouveau test, `test_c2_walproposer_slot_invalidated`. `test_c2_max_slot_wal_keep_size` attend désormais la majorité des safekeepers avant chaque checkpoint, vérifie que `wal_proposer_slot` n'est jamais `lost` et garde ses assertions sur `c2_slot` ; en cas d'attente expirée, l'erreur donne la position de chaque safekeeper. Les deux tests passent en local en v17 et v18 (a et b), et en CI : Build and Test 51771331143 vert, 37 tests de contrat sur 37 en v17 comme en v18. Un run suivant (51804056197) a échoué une fois en v18 dans `test_c2_walproposer_slot_invalidated` : à la reconnexion après le retour des safekeepers, le compute ne répondait plus (« Connection refused »), donc Postgres s'était arrêté. Non reproduit en local (6 passages sur 6 avec les images de ce run, 90 élections du walproposer sans PANIC). Le test relève désormais l'état du compute et les lignes PANIC/FATAL de son journal si cela se reproduit. Les deux runs suivants sont verts, dont Build and Test 51839088451 (46 jobs verts, contrat v17 et v18 compris). Hypothèse non confirmée : les relances répétées du walproposer divergent l'historique des termes entre safekeepers et déclenchent le PANIC de clôture de `walproposer.c` ; ce serait une autre manifestation du même défaut, qui s'arrête dès que le slot n'est plus invalidé. **Corrigé dans 1.0.1** (fork 0cfea42e0 en v17, 5c663aa2e en v18) : `wal_proposer_slot` n'est plus invalidé, et le WAL que les safekeepers n'ont pas reçu est gardé au-delà de la limite. Le test est retourné en `test_c2_walproposer_slot_kept` (`ci/walproposer-slot-test`, 56467e1c9) : il échoue sur les images 1.0.0 (v17 et v18 : slot `lost`, safekeepers figés, commit toujours bloqué après 120 s) et passe sur 1.0.1 (16 passages sur 16 au total, sur les images CI du correctif puis sur 1.0.1, sans arrêt de Postgres).
  - *D1* : création de branche en 0,03 s (v17) et 0,011 s (v18) en médiane, premier `SELECT` en 1,03 s et 0,86 s ; commit le plus long du parent pendant les opérations : 52 ms et 41 ms, 0 erreur.
  - *D2* : la création à un LSN pas encore ingéré attend environ 5,05 s ; le contenu de la branche (md5) est celui du parent à ce LSN ; un LSN qui n'arrive jamais est refusé (406, « Timed out while waiting for WAL record »).
  - *D3* : en a, refus d'un LSN non protégé en 406 ; en b, via le storage controller, en 409 (« Conflict: … 406 Not Acceptable »). Dans les deux topologies, la branche au LSN protégé est créée et un primaire y lit ses 20 000 lignes : le bogue de la première construction ne se reproduit plus.
  - *D4* : supprimer ou archiver d'abord le parent est refusé (412) ; un compute sur une timeline archivée ne démarre pas (« timeline is archived ») ; après désarchivage, compute prêt en 0,49 s (v17) et 0,69 s (v18), 1 000 lignes ; supprimer le parent après l'enfant est accepté.

### Point 2 : un commit annulé n'est plus acquitté

- **Correctif** : dans le fork PostgreSQL v17, `SyncRepWaitForLSN` (`src/backend/replication/syncrep.c`). Quand `synchronous_standby_names = 'walproposer'` et qu'une annulation arrive pendant l'attente des safekeepers, la session se termine au lieu de renvoyer un WARNING suivi d'un succès. Le correctif reprend le chemin existant de `pg_terminate_backend` : WARNING, plus aucune réponse au client, puis fin du processus une fois le commit local nettoyé. Un `ereport(FATAL)` direct n'est pas possible à cet endroit : la transaction est déjà commitée localement, et une erreur à ce stade devient un PANIC.
  - Commit du fork : 45d48b394 sur la branche `REL_17_STABLE_neon_syncrep_cancel`, enfant direct de e3cce7ee5 (`REL_17_STABLE_neon_17.12` avancée jusqu'à ce commit à la fusion).
  - Branche : `pg17/unconfirmed-commit` (sous-module v17 → 45d48b394, `vendor/revisions.json`, test de régression).
- **Comportement par cause d'interruption** (pendant l'attente des safekeepers) :

  | Cause | Avant | Après |
  |---|---|---|
  | `pg_cancel_backend` | succès + WARNING | WARNING, puis connexion fermée (erreur côté client) |
  | annulation par le client (requête d'annulation du pilote) | succès + WARNING | idem |
  | `pg_terminate_backend` | connexion fermée (inchangé) | inchangé |
  | `statement_timeout`, `transaction_timeout` | **n'interrompent pas l'attente** | inchangé : le commit attend la confirmation |

  PostgreSQL désactive `statement_timeout` avant le commit (`finish_xact_command`, `postgres.c:2808`) et `transaction_timeout` dans `CommitTransaction` (`xact.c:2324`). Un délai d'expiration ne met donc jamais fin à l'attente des safekeepers : le commit reste en attente, sans succès ni erreur, jusqu'à ce qu'une majorité le confirme. C'est sûr (aucun succès sans confirmation), mais un client qui compte sur `statement_timeout` pour borner un commit restera bloqué tant que le quorum manque.
- **Conséquence pour les clients : ne pas rejouer à l'aveugle.** Après cette annulation, l'issue de la transaction est inconnue : elle est commitée localement, devient durable si une majorité de safekeepers la confirme ensuite, et disparaît si le compute est clôturé avant. Le client doit vérifier son effet avant de la rejouer ; une relance automatique sur perte de connexion (pilote, pooler) peut appliquer deux fois une transaction non idempotente.
- **Limites connues** : non couverts par un test, les autres appelants de l'attente dans ce mode (transactions préparées, `PREPARE TRANSACTION` et `COMMIT PREPARED` ; autovacuum ou worker d'arrière-plan annulé pendant son commit, qui se termine désormais au lieu de continuer). Une confirmation qui arrive au moment même où l'annulation est traitée termine aussi la session, alors que le commit est durable : l'issue reste « inconnue » pour le client, ce qui est sûr.
- **Sans effet ailleurs** : les autres sessions continuent, le postmaster ne redémarre pas (`pg_postmaster_start_time` inchangé, aucun « terminated by signal » dans le journal). Une annulation hors de cette attente (par exemple pendant un `pg_sleep`, ou un `statement_timeout` sur une requête) se comporte comme avant : erreur `QueryCanceled`, session conservée.
- **Tests** : `test_runner/regress/test_unconfirmed_commit.py`.
  - `test_unconfirmed_commit_not_acknowledged[pg_cancel_backend, client_cancel, pg_terminate_backend]` : 2 safekeepers sur 3 arrêtés, le commit attend (`wait_event = SyncRep`), puis interruption. Vérifie : aucun succès, erreur `OperationalError`, session terminée, message attendu dans le journal, autre session et postmaster intacts, commits de nouveau confirmés au retour des safekeepers. Échoue sans le correctif pour les deux annulations (le client reçoit un succès).
  - `test_timeout_does_not_end_safekeeper_wait[statement_timeout, transaction_timeout]` : délai de 2 s ; 6 s plus tard, le commit attend toujours, sans succès ni erreur ; il est acquitté dès que les safekeepers reviennent.
  - `test_cancel_outside_safekeeper_wait_unchanged`.
  - Ces tests tournent en v17 et, depuis le port (c69c542f8), en v18.
- **Mesure avant/après** (déploiement de test, topologie a, `test_a3_cancelled_commit_is_acknowledged`, même stockage, seule l'image du compute change ; `results/a3-cancel-v17/`) :

  | Compute | Vue du client | Ligne présente après clôture |
  |---|---|---|
  | `compute-node-v17:latest` (1.0.0-rc.3, sans correctif) | `success`, WARNING « canceling wait for synchronous replication » | non : commit acquitté puis perdu |
  | `compute-node-v17:51129783496`, image CI de `pg17/unconfirmed-commit` avant rebasage (e6e7c95e5, avec correctif) | erreur « server closed the connection unexpectedly », WARNING « canceling the wait for the safekeepers and terminating connection » | non, mais le client a reçu une erreur |

  Dans les deux cas, l'annulation intervient 2 s après le début du commit. Le test de contrat, écrit pour constater l'ancien comportement, échoue désormais : c'est attendu.
- **CI** : après rebasage sur 7cba7c734 (commit 18293d8a1) :
  - « Extra platform builds » 51488699878 : vert, construction macOS comprise.
  - Build and Test 51488700100 : 44 jobs verts, dont les 8 jobs de régression v17 (x64 et arm64, avec et sans LFC, nouveaux tests compris) et `contract-tests` v17 et v18. **Un job rouge** : `test-images (arm64, v17)`, étape « Test extension upgrade ». Le compute en cause est l'ancienne image de référence (`compute-node-v17:release-compute-9073`), qui ne contient pas le correctif : `FATAL: database "contrib_regression" does not exist`. Cause : le script `docker-compose/test_extensions_upgrade.sh` crée la base, puis branche aussitôt la timeline sans LSN ; le pageserver branche au dernier WAL ingéré, qui peut précéder le `CREATE DATABASE`. C'est la même course qu'en C5. Le même job est vert en x64 v17, en arm64 v18 et sur le point 3.
  - Correctif de la course, sujet séparé : branche `ci/ext-upgrade-branch-lsn` (b0c420eaf). Le script branche au LSN d'insertion du compute, que le pageserver attend, puis vérifie que la branche contient la base, avec un message qui nomme la cause. Pas de test qui échoue de façon déterministe sans ce correctif : la course dépend du délai d'ingestion. La CI du point 2 ne sera formellement verte qu'après une relance du job (droits sur le dépôt nécessaires) ou un rebasage sur `main` une fois ce correctif fusionné.
- **Port en v18** (branche `pg18/unconfirmed-commit`, c69c542f8, construite sur `pg17/unconfirmed-commit` ; fork 21c2f3688 sur `REL_18_STABLE_neon_unconfirmed_commit`) : même modification de `syncrep.c` ; les tests de régression et le test de contrat A3 attendent le correctif en v17 et en v18. Build and Test 51539674106 vert, tests de contrat v17 et v18 compris.
- **Rejeu sur les images CI du port** (tag 51539674106, épinglées par empreinte : `neon@sha256:1f1b3006…`, `pageserver --version` c69c542f8 ; `compute-node-v17@sha256:21a10f25…` ; `compute-node-v18@sha256:5ed557bc…`), topologies a et b. Résultats dans `results/syncrep-port-v17/` et `results/syncrep-port-v18/`.

  | Vérification | v17 | v18 |
  |---|---|---|
  | A3, commit annulé pendant l'attente (topologie a) | erreur « server closed the connection unexpectedly » après le nouveau WARNING ; 0 ligne après clôture | idem |
  | Clôture sous charge, au repos, compute neuf (a et b) | 6/6 : 0 commit après la clôture, 0 commit confirmé absent ; 0,57 à 1,15 s | 6/6 : idem ; 0,40 à 1,38 s (73 commits confirmés sous charge en a, même effet d'ordre d'exécution qu'au § Point 1) |
  | C2 (a et b) | 2/2 | b : OK ; a : **échec**, l'arrêt brutal décrit au § Point 1 (« C2 en CI ») |
  | C5 (a et b) | 2/2 | 2/2 |

  L'échec de C2 en v18, topologie a, reproduit celui de la CI : invalidation faite (`wal_removed`), puis slot revenu valide après `docker restart` et de nouveau décodable dans un nouveau conteneur. Le test a été corrigé (attente de la majorité des safekeepers avant le redémarrage) ; sur les mêmes images, il passe 6 fois sur 6 en v18 (3 fois en a, 3 fois en b) et 2 fois sur 2 en v17.
- **Avant le rebasage**, le cas `statement_timeout` du test échouait sur les 4 jobs de régression v17 (« the commit is still waiting ») : l'hypothèse du test était fausse, pas le correctif. Le cas a été déplacé dans `test_timeout_does_not_end_safekeeper_wait`, qui vérifie le comportement réel.

### Point 3 : champs dédiés de la spec et identité du compute

- **Correctif** : `compute_ctl`, branche `ci/compute-spec-guards`.
  - `compute_tools/src/config.rs` : quand la spec renseigne un champ dédié, le réglage correspondant de `cluster.settings` est ignoré et `compute_ctl` journalise `ignoring <réglage> from the spec's cluster.settings: it is set from the spec's dedicated field`. Réglages concernés : `neon.safekeepers`, `neon.pageserver_connstring`, `neon.stripe_size`, `neon.tenant_id`, `neon.timeline_id`. La comparaison ignore la casse. Sans champ dédié, `cluster.settings` s'applique comme avant.
  - `compute_tools/src/compute.rs` et `http/routes/configure.rs` : sur un compute en marche, `POST /configure` refuse avec **409 Conflict** un changement de `tenant_id`, de `timeline_id` ou de mode (primaire, statique, réplica). Messages : `cannot change the tenant of a running compute from X to Y: start a new compute instead` (idem pour `timeline`) et `cannot change the mode of a running compute from … to …: use /promote to promote a replica, or start a new compute`. Le compute reste `running` et accepte les reconfigurations suivantes.
- **Tests** :
  - unitaires (`cargo test -p compute_tools`) : `dedicated_fields_override_cluster_settings`, `cluster_settings_used_without_dedicated_fields`, `reconfiguration_keeps_tenant_timeline_and_mode`. Avec les correctifs désactivés, les deux premiers échouent.
  - régression (`test_runner/regress/test_compute_reconfigure.py`) : `test_cluster_settings_do_not_override_storage_fields` (un `neon.safekeepers` erroné et un autre `neon.timeline_id` dans `cluster.settings` n'ont aucun effet, les écritures continuent, le journal contient l'avertissement) et `test_configure_refuses_tenant_timeline_or_mode_change` (409 et message pour chacun des trois cas).
- **CI après rebasage sur 7cba7c734** (commit 561f6f1cc) : Build and Test 51488705015 vert ; tests de régression debug 51488705124 verts. « Extra platform builds » 51488704891 : tous les jobs verts sauf la construction macOS. À la troisième tentative, ce job a obtenu un runner ; les étapes « Build all » et « Check that no warnings are produced » ont réussi, puis la sauvegarde du cache cargo, étape de fin de job, a dépassé la limite d'une heure du job (« The job has exceeded the maximum execution time of 1h0m0s »), qui est donc marqué annulé. Aucune étape de construction ou de contrôle n'a échoué, mais la CI n'est pas formellement verte ; une relance demande les droits sur le dépôt.
- **CI avant rebasage** : Build and Test 51368520708 vert sur bde7e668c (46 jobs réussis, dont les 8 jobs de régression v17, x64 et arm64, avec et sans LFC) ; tests de régression debug 51368520486 verts. « Extra platform builds » 51368520519 : tous les jobs verts sauf la construction macOS, annulée trois fois faute de runner macOS disponible (« not acquired by Runner »), sans lien avec le code ; à relancer par quelqu'un qui a les droits sur le dépôt.
- **Pour le control plane** : depuis sa propre correction, ses specs ne mettent plus ces réglages dans `cluster.settings`. Le correctif protège contre les specs anciennes ou écrites à la main ; l'avertissement dans le journal de `compute_ctl` permet de les repérer.

### Point 4 : migration de safekeepers sous 1 s — conception chiffrée, pas de correctif

La conception s'est révélée plus lourde et plus risquée que l'estimation initiale (3 à 5 jours). Conformément à la demande, aucun correctif partiel n'a été écrit.

**Constat, plus lourd que prévu.** Le walproposer ne redémarre pas une fois mais par **deux chemins**, tous deux par FATAL, donc avec le délai `bgw_restart_time` de 1 s :

1. `assign_neon_safekeepers` (`pgxn/neon/walproposer_pg.c:402-437`) : toute nouvelle liste `neon.safekeepers`, donc une fois pour la configuration conjointe et une fois pour la finale ;
2. `RecvAcceptorGreeting` (`pgxn/neon/walproposer.c:944-979`) : un safekeeper qui annonce une génération plus récente que celle du walproposer (« restarting to adopt mconf generation »), dès que le storage controller a basculé les safekeepers, souvent avant que le compute ait reçu sa nouvelle liste.

Une fois élu, le walproposer ne revient jamais à sa boucle : il diffuse le WAL depuis une seconde boucle infinie (`StartProposerReplication` puis `WalSndLoop`, `walproposer_pg.c:1450-1575`), appelée au fond de la pile de la première. Il tient alors un slot de réplication, une entrée walsender (`MyWalSnd`), un `WaitEventSet`, une connexion libpq et un lecteur de WAL par safekeeper. « Fermer les connexions et relancer l'élection » demande donc une vraie reprise sur erreur dans le bgworker, pas un simple retour de fonction. Les auteurs du code en amont le notent eux-mêmes (`walproposer.c:957-966`).

**Conception proposée.**

- *Redémarrage dans le processus.* `WalProposerMain` installe un point de reprise (`sigsetjmp` + `PG_exception_stack`, comme `PostgresMain` pour un walsender). Les deux chemins ci-dessus lèvent `ereport(ERROR)` avec un code dédié au lieu de FATAL. Au point de reprise : `ReplicationSlotRelease`, état walsender remis à `STARTUP`, `PQfinish` de chaque connexion, libération des lecteurs de WAL et du `WaitEventSet`, puis suppression d'un contexte mémoire propre à l'instance (tout ce que `WalProposerCreate` alloue y est placé). On relit `neon.safekeepers`, on recrée l'instance et on relance l'élection immédiatement, sans attendre 1 s.
- *Ce qui ne change pas.* `bgw_restart_time` reste à 1 s : un vrai crash garde ce délai, ce qui évite que deux computes concurrents se relancent l'un l'autre en boucle. Le protocole est celui d'un redémarrage : nouveau terme, nouvelle élection, quorum calculé par le code existant sur les membres de la configuration (majorité dans chaque ensemble en configuration conjointe). Aucun commit n'est acquitté entre-temps : les backends restent dans `SyncRepWaitForLSN` jusqu'à la confirmation par le nouveau quorum. Le correctif du point 2 garantit qu'une annulation pendant cette attente ne renvoie pas de succès.
- *Pour éviter le double redémarrage.* Le walproposer doit adopter dans la même reprise la plus haute génération vue : celle de la liste et celle des safekeepers. C'est la piste notée en amont, `walproposer.c:957-960`.
- *Mode sync-safekeepers (et clôture).* Inchangé : il garde FATAL, son appelant (`compute_ctl` ou l'opération de clôture) le relance.

**Cas de sûreté à couvrir, avec le test associé.**

| Cas | Attendu | Test |
|---|---|---|
| Configuration conjointe (ancien + nouveau) | élu seulement avec une majorité dans chacun des deux ensembles ; aucun commit acquitté sans elle | simulation `safekeeper/tests/walproposer_sim` : nouveau scénario « changement de liste pendant l'écriture », vérifié par l'oracle de linéarisabilité existant |
| Safekeeper injoignable pendant la migration | pas d'élection sans quorum, reprise dès qu'il revient ; pas d'erreur côté client, commits en attente | simulation (partition réseau) + `test_safekeeper_migration.py` (arrêt d'un safekeeper pendant la migration) |
| Clôture concurrente | l'ancien walproposer, réélu dans le processus, constate qu'un autre proposer a été élu et s'arrête (comportement d'aff1b3d19, à conserver sur le nouveau chemin) | `test_fence_timeline` + variante « clôture pendant une migration » |
| Compute resté sur une ancienne génération | refusé par les safekeepers de la nouvelle génération ; il adopte la plus récente, ou reste bloqué sans acquitter | simulation + `test_safekeeper_migration.py` (compute qui ne reçoit pas la nouvelle liste) |
| Fuites | mémoire et descripteurs stables après 100 redémarrages dans le processus | test de régression dédié (compte des fd et de `pg_backend_memory_contexts`) |

**Critère de réussite** (celui de la demande) : 10 migrations sous écriture continue, commit le plus long sous 1 s, aucune erreur chez l'écrivain, aucun commit confirmé perdu (comparaison avec la liste des commits acquittés).

**Coût estimé : 6 à 9 jours**, plus une à deux journées d'attente CI.

- Reprise sur erreur et libération des ressources : 2 à 3 jours.
- Adoption de la génération dans une seule reprise : 1 jour.
- Scénarios de simulation : 1,5 à 2 jours.
- Tests de régression : 1,5 à 2 jours, dont la mesure sur 10 migrations.
- Portage v18 : environ 0,5 jour, le code est dans `pgxn/neon`, commun aux versions.

**Risque : moyen à élevé.** Le code touché est le protocole de consensus. La reprise sur erreur d'un bgworker qui fait aussi office de walsender n'existe nulle part ailleurs dans le dépôt, et une fuite ou un état partiellement réinitialisé ne se verrait qu'en charge.

**D'ici là**, le control plane planifie les migrations de safekeepers hors des périodes sensibles et compte une pause d'environ 1,3 s par migration (mesure F2). Pendant ce temps, les commits attendent ; ils ne sont pas perdus.

### Hors périmètre : correctifs PostgreSQL à reporter en v18 et v19

| Correctif | v17 | v18 | v19 | Conflits prévisibles |
|---|---|---|---|---|
| Slots invalidés persistés au redémarrage (C2) | e3cce7ee5 | porté : sous-module 6509dcf72 (dans `main`, vérifié par le rejeu C2 sur `compute-node-v18:1.0.0`) | porté : sous-module 87af32d9b (dans `main`, non rejoué : pas d'image v19) | — |
| Slot du walproposer gardé hors de `max_slot_wal_keep_size` (risque 7) | 0cfea42e0 | fork 5c663aa2e (aussi hors de `idle_replication_slot_timeout`), dans `main` (9371e20d7), publié dans 1.0.1 | à faire | v19 : à porter aux deux mêmes endroits (`InvalidatePossiblyObsoleteSlot`, `KeepLogSeg`) ; `test_c2_walproposer_slot_kept` le vérifie. |
| Commit annulé non acquitté (point 2, A3) | 45d48b394 | porté : fork 21c2f3688, sous-module dans `main` (c69c542f8), publié dans 1.0.0 | à faire | v18 : le correctif s'applique sans conflit (`patch --dry-run` sur `syncrep.c` de la branche v18 du fork Neon amont : bloc d'attente identique). v19 : non vérifié ; à surveiller, la gestion des interruptions évolue d'une version à l'autre (`ProcessInterrupts`, codes d'attente). Le test `test_unconfirmed_commit.py` et le test de contrat A3 attendent le correctif en v17 et v18. |

## Synthèse de la première campagne

| Point | Question | Réponse | Mesures | Preuve (test, ligne de code) | Correction faite (commit) ou proposée |
|---|---|---|---|---|---|
| **A1** [EXIGENCE] | Un `term_bump` sur une majorité de safekeepers empêche-t-il un compute vivant de commiter ? | **Non** avec `term_bump`. **Oui** avec l'opération « clôturer la timeline » ajoutée, sous condition (voir la colonne de droite et § A1). | `term_bump` sur 2 safekeepers sur 3 : 4 959 commits confirmés après le bump, walproposer réélu au terme 4 environ 1 s plus tard, commit max 1 042 ms, compute toujours `running`.<br>Clôture avant correction : efficace sous charge (0 commit après), **inefficace** sur une timeline au repos (3 427 commits après).<br>Clôture après correction : 0 commit après, sous charge comme au repos ou sur un compute qui vient de démarrer ; durée 0,45 à 1,8 s ; l'ancien Postgres s'arrête (PANIC). | `test_a_fencing.py::test_a1_term_bump_majority`, `test_a1_fence_timeline[busy,idle,pristine]` ; `results/test_a1_*.json`, `results/patched/*.json`.<br>`safekeeper/src/state.rs:245` : `term_bump` ne change que `acceptor_state.term`.<br>`pgxn/neon/walproposer.c:1841` : FATAL « rejected our request ».<br>`walproposer_pg.c:701` : `bgw_restart_time = 1`.<br>`walproposer.c:1427` : redémarrage accepté si le dernier terme est le sien.<br>`walproposer.c:1269` : sync-safekeepers sort sans écrire de terme. | **Faits** : aff1b3d19 (mode « fence » de sync-safekeepers, refus de reprendre une timeline, test `test_fence_timeline`) ; 9490e49c2 (`compute_ctl` ne relance plus sync-safekeepers après un crash, sinon il interrompt le nouveau primaire).<br>**Conditions** : `restart_after_crash=off` (`compute/manifest.yaml:82`).<br>Validé par la CI (run 50899600530). |
| **A2** | Que fait `compute_ctl` quand son walproposer perd le mandat ? Que voient les clients ? | **Rien** si le mandat est repris (après un `term_bump`) : le walproposer redémarre seul en environ 1 s, Postgres et `compute_ctl` ne bougent pas. Si Postgres meurt (clôture, kill), `compute_ctl` **ne le relance pas** et sort avec le code 1. | Après un `term_bump` : statut `running`, `pg_postmaster_start_time` inchangé, une pause de commits d'environ 1 s.<br>Après la mort de Postgres : `Postgres exited with code signal: 9`, conteneur sorti avec le code 1, clients en erreur `terminating connection due to unexpected postmaster exit` ou `server closed the connection unexpectedly`. Un commit en attente de réplication ne reçoit jamais de succès. | `test_a2_compute_ctl_after_postgres_exit`, `test_a1_term_bump_majority`.<br>`compute_tools/src/compute.rs:700-704` (attend Postgres, puis sort) ; `compute.rs:1126-1162` (nettoyage). | — |
| **A3** | Une fois le compute mort, quel est le bon dernier LSN commité : `max(commit_lsn)` ou le `flush_lsn` de la majorité ? | **Le `flush_lsn` de la majorité**, c'est-à-dire le LSN que renvoie sync-safekeepers (ou l'opération de clôture). `max(commit_lsn)` peut être en retard. | 5 kills en cours d'écriture : dans 2 cas sur 5, `max(commit_lsn)` était **inférieur** au `flush_lsn` majoritaire. Le pageserver n'avait que `commit_lsn` tant que sync-safekeepers n'avait pas tourné. Le LSN renvoyé par sync-safekeepers était égal au `flush_lsn` majoritaire dans 5 cas sur 5. Aucun commit confirmé perdu.<br>**Mais** un commit annulé pendant l'attente de réplication est acquitté au client (succès + WARNING) puis **absent** après la clôture. | `test_a3_last_committed_lsn`, `test_a3_cancelled_commit_is_acknowledged`.<br>`safekeeper/src/safekeeper.rs:1255-1281` (`commit_lsn` mis à jour en retard) ; `walproposer.c:1139-1146` (choix du donneur) ; `vendor/postgres-v17/src/backend/replication/syncrep.c:317-325` (annulation = WARNING, transaction déjà commitée localement). | **Fait, non publié** : la session se termine au lieu d'acquitter (point 2, branche `pg17/unconfirmed-commit`, fork 45d48b394). |
| **B1** | Le compute de la timeline détachée doit-il redémarrer ? | **Non.** | 0 erreur, commit max 38 ms, pas de redémarrage du postmaster, statut `running`. `libpagestore` se reconnecte seul au reset du tenant. | `test_b_detach.py::test_b_detach_ancestor` ; `results/test_b_detach_ancestor.json`. | — |
| **B2** | Règles de reparentage des sœurs et des enfants ? | Les sœurs de même parent avec `ancestor_lsn <= LSN de la branche détachée` sont reparentées sous la branche détachée. Les sœurs plus récentes restent sur le parent. Les enfants de la branche détachée ne bougent pas. Le mode v1 exige un ancêtre racine. | S_early et S_same ont été reparentées ; S_late reste sur P ; G (enfant de C) reste sur C. | `test_b_detach_ancestor` ; `pageserver/src/tenant/timeline/detach_ancestor.rs:1268` (règle `<=`), `:370-373` (ancêtre racine). | — |
| **B3** | La réplication logique parent → détachée survit-elle ? Le slot du parent reste-t-il valide ? | **Oui** pour les deux. | La souscription a continué de recevoir (670 puis 852 lignes) ; le slot sur P est resté `active`, `wal_status=reserved`, `restart_lsn` en progression. | `test_b_detach_ancestor`. | — |
| **B4** [EXIGENCE] | Effet sur l'ancêtre ? | **Oui sous condition** (I0 respecté dans les mesures). Le detach **réinitialise tout le tenant** : arrêt puis réattachement de toutes ses timelines, en 120 à 160 ms ici. Ce temps croît avec la taille du tenant. | Écrivain du parent : 0 erreur, max 32 ms (58 ms dans une seconde mesure).<br>Lectures du parent hors cache (table de 59 Mo, `shared_buffers` 16 Mo, sans LFC) : 0 erreur, max 222 ms (130 ms avant le detach). | `test_b_detach_ancestor`, `test_b4_detach_parent_cache_misses` ; journal du pageserver : `timeline_shutdown{shutdown_mode=Reload}` pour toutes les timelines, puis `attach` et `activation attempt finished`.<br>`detach_ancestor.rs:956-962`, `tenant/mgr.rs:2147` (arrêt `Reload` du tenant). | Risque résiduel I0 (§ Risques I0, n° 3). |
| **C1** | Où est retenu le WAL d'un slot inactif ? Qu'est-ce qui grossit ? | **Uniquement le `pg_wal` local du compute**, jusqu'au prochain redémarrage. Les safekeepers et le stockage objet ne tiennent pas compte des slots. Après un redémarrage, le slot reste décodable : le walsender relit l'ancien WAL depuis les safekeepers. | Après 128 Mio de WAL avec un slot inactif : `pg_wal` du compute = 192 Mio (le segment le plus ancien est celui du `restart_lsn` du slot). Après redémarrage : `pg_wal` = 1 segment (16 Mio), décodage depuis le `restart_lsn` OK (`[walsender] closing remote connection as available_lsn ... crossed`).<br>Topologie a : les safekeepers **ne purgent jamais** leur WAL (203 Mo par safekeeper pour cette timeline, `remote_consistent_lsn_visible` = 0/0), avec ou sans slot. | `test_c_slots.py::test_c1_inactive_slot_retention`.<br>Horizon des safekeepers sans les slots : `safekeeper/src/remove_wal.rs:17-33`. WAL distant supprimé seulement avec la timeline : `wal_backup.rs:653-712`. Lecture distante : `pgxn/neon/neon_walreader.c:174-199`.<br>Topologie a : `pageserver/src/deletion_queue/validator.rs:139-178`, `walreceiver_connection.rs:544`. | Topologie a : voir § Exigences non satisfaites, n° 3. |
| **C2** [EXIGENCE] | `max_slot_wal_keep_size` borne-t-il la rétention (unreserved → lost) ? | **Oui sur le compute**, le seul endroit où un slot retient du WAL. **Mais l'état `lost` ne survivait pas à un redémarrage** : le slot revenait `unreserved` et décodable. **Corrigé.** | Avec 32 Mo : `reserved` à 16 et 32 Mio écrits, puis `lost` (`invalidation_reason=wal_removed`) à 48 Mio ; décodage refusé ; `pg_wal` = 64 Mio. Après `docker restart` puis nouveau conteneur : slot `unreserved`, `restart_lsn` restauré à 0/15A2630, décodage de nouveau possible (59 changements). | `test_c2_max_slot_wal_keep_size`.<br>`vendor/postgres-v17/src/backend/replication/slot.c:2138` : la sauvegarde via le pageserver est sautée quand `restart_lsn` est invalide, ce qu'est justement un slot invalidé (`slot.c:1721-1722`). | **Fait** : cadf9380a (sous-module v17 e3cce7ee5 + `pageserver/src/basebackup.rs` + test `test_invalidated_slot_survives_restart`), validé par la CI (run 50899600530).<br>**Limite restante** : un slot invalidé par le checkpoint d'arrêt lui-même n'est pas persisté. Ce checkpoint invalide les slots après avoir écrit son enregistrement, quand plus aucun WAL ne peut être écrit (`xlog.c:7390`, puis `:7479`). Le slot revient alors dans son état précédent. Un `CHECKPOINT` juste avant l'arrêt rend ce cas peu probable.<br>**Rejoué sur 1.0.0** (v17 et v18, topologies a et b) : le slot reste `lost`.<br>**Nouveau constat** : la même limite s'applique au slot du walproposer ; si une majorité de safekeepers prend plus de retard que `max_slot_wal_keep_size`, le compute supprime du WAL qu'ils n'ont pas reçu et ne peut plus commiter (risque 7). **Corrigé dans 1.0.1** (`test_c2_walproposer_slot_kept`). |
| **C3** [EXIGENCE] | Le slot survit-il à un redémarrage et à un changement d'hôte, en gardant sa position ? | **Oui sous condition.** Le slot et son `restart_lsn` survivent à tous les modes d'arrêt. `confirmed_flush_lsn` n'est persisté qu'au checkpoint suivant, ou quand `restart_lsn` avance (comportement standard de PostgreSQL). Il faut donc une livraison au moins une fois, côté consommateur. | `docker restart` (SIGTERM), `/terminate` + nouveau conteneur, SIGKILL + nouveau conteneur, checkpoint + SIGKILL : position conservée, 0 ligne relivrée.<br>Slot neuf consommé puis SIGKILL avant tout checkpoint : `confirmed_flush` revenu à la création, **100 lignes relivrées**. | `test_c3_slot_survives_restart_and_move`.<br>`logical.c:2024-2041` (sauvegarde quand `restart_lsn` avance) ; `logical.c:2059-2071` (`confirmed_flush` en mémoire) ; `slot.c:2138` (persistance via le pageserver). | — |
| **C4** | `logical_replication_monitor` : limites, valeurs élevées, recommandées, -1 ? | Deux réglages : `neon.logical_replication_max_snap_files` (10000) et `neon.logical_replication_max_logicalsnapdir_size` (8000 kB), tous deux `PGC_SIGHUP`, -1 = désactivé. Toutes les 10 s, le moniteur supprime **tous** les slots logiques sous le seuil, **actifs compris** (SIGTERM au walsender). **Bogues** : la limite de taille ne s'appliquait jamais, et `max_snap_files=0` lisait l'indice -1. **Corrigés.** | Défauts : rien supprimé (27 fichiers `.snap`, environ 4 Kio).<br>`max_snap_files=3` : slot inactif et slot actif mais en retard supprimés, consommateur à jour conservé.<br>Limite de taille 1 kB : rien supprimé (bogue).<br>`max_snap_files=0` : tous les slots logiques supprimés.<br>Un fichier `.snap` fait environ 150 octets. | `test_c4_logical_replication_monitor`, `test_c4_monitor_zero_files`.<br>`pgxn/neon/logical_replication_monitor.c:79` (taille jamais sommée), `:134` (indice -1), `:145`, `:333` (SIGTERM au propriétaire), `:23` (10 s). | **Fait** : b8ff047d4 (+ tests `test_obsolete_slot_drop_by_snapdir_size`, `test_obsolete_slot_drop_zero_snap_files`). Recommandations au § C4. |
| **C5** [EXIGENCE] | `drop_subscriptions_before_start: true` supprime-t-il les souscriptions héritées sans toucher au slot distant du parent ? | **Non avant correction** : seules les bases listées dans `spec.cluster.databases` étaient traitées, et la base `postgres` était ignorée. La branche gardait des souscriptions actives sur les slots du parent et **pouvait les consommer : perte de données pour le parent**. **Corrigé.** Sur les bases traitées, le slot distant est bien préservé (`SET (slot_name = NONE)`). | `databases: []` : aucune souscription supprimée, `drop_subscriptions_done` marqué quand même.<br>`databases: [appdb]` : `appdb` nettoyée et slot `sub_app` du publisher conservé ; `postgres` non nettoyée.<br>Parent arrêté 12 s : la branche prend le slot `sub_pg` et consomme 50 lignes ; au redémarrage, le parent a 20 lignes dans `postgres` contre 70 sur le publisher. | `test_c5_drop_subscriptions_before_start`.<br>`compute_tools/src/spec_apply.rs:235-241` (bases de la spec + `postgres`) ; `spec_apply.rs:1050` (`postgres` ignorée) ; `sql/drop_subscriptions.sql` ; `config.rs:359-364` ; `compute.rs:2197` (souscripteurs réactivés après la spec). | **Fait** : 249bcd800 (toutes les bases, y compris `postgres` et celles absentes de la spec ; test `test_subscriber_branching_all_databases`). Toujours requis : `skip_pg_catalog_updates: false`. Validé par la CI (run 50899600530).<br>**Rejoué sur 1.0.0** (v17 et v18, topologies a et b) : aucune souscription restante, aucune ligne perdue. |
| **C6** [EXIGENCE] | `pg_create_logical_replication_slot` sous charge : durée, effet sur les écrivains, blocage par une longue transaction, interruption ? | **Oui.** Création en 0,1 s sous charge, sans effet sur les écrivains. Une transaction ouverte qui a un xid **bloque** la création jusqu'à sa fin. `statement_timeout` et `pg_cancel_backend` l'interrompent proprement, sans laisser de slot. | Sous charge : 0,097 s, commit max de l'écrivain 19 ms.<br>Derrière une transaction ouverte : attente `Lock/transactionid` ; `statement_timeout=5s` donne une erreur après 5,0 s ; `pg_cancel_backend` donne une erreur ; aucun slot restant. La création se termine 12 ms après le commit de la longue transaction.<br>Écrivain sur tout le test : 0 erreur, max 60 ms. | `test_c6_create_slot_under_load`. | — |
| **D1** [EXIGENCE] | Branche au LSN qui vient d'être commité, sous charge : p50/p99/max du parent, temps de création, premier SELECT ? | **Oui.** | 5 essais : création 0,037 à 0,107 s ; premier SELECT sur la branche après 1,9 à 3,4 s (démarrage du compute compris).<br>Parent pendant la création : max 5 à 54 ms ; pendant création + démarrage du compute : p50 5 à 11 ms, p99 34 à 62 ms, max 39 à 84 ms ; 0 erreur. Référence sans opération : p50 2,3 ms, p99 10 ms. | `test_d_branches.py::test_d1_branch_under_load`. | — |
| **D2** | L pas encore arrivé au pageserver : attente, erreur ou délai ? Contenu exactement celui du parent à L ? | **Attente** jusqu'à `wait_lsn_timeout` (300 s par défaut), puis **406**. Contenu **identique** au parent à L. | L à +256 Kio : création après 5,25 s d'attente. Contenu de la branche = celui d'un compute statique du parent à L (815 lignes, même md5), différent du parent actuel.<br>L jamais atteint : 406 « Timed out while waiting for WAL record » après 300,0 s. | `test_d2_branch_lsn_not_yet_at_pageserver`.<br>`pageserver/src/tenant.rs:2764-2777`, `pageserver_api/src/config.rs:661` (300 s), `http/routes.rs:703-706` (406). | — |
| **D3** | Protéger L : `pitr_interval` ou bail de LSN ? | **Bail de LSN** pour un L précis : renouvelable, 10 min par défaut, en mémoire seulement mais GC suspendu pendant une durée de bail après un attachement. `pitr_interval` protège une fenêtre glissante, pour tout le tenant. Un bail demandé trop tard (L sous le cutoff GC) est refusé (500). | Avec `pitr_interval=0` et bail de 30 s : GC a retiré 15 couches et en a gardé 23 pour le bail.<br>Branche au L protégé : OK (20 000 lignes). Branche à un L non protégé : 406 « less than latest GC cutoff ». Bail tardif : 500.<br>Via le storage controller, la réponse au bail était `null` (**corrigé**). | `test_d3_protect_lsn`.<br>`http/routes.rs:2233-2263` (bail), `:2253-2257` (500) ; `tenant.rs:190-199` (grâce après attachement), `:5040-5052` (406) ; `storage_controller/src/http.rs:705-709` (réponse `()`). | **Fait** : 3806d0be7 (le storage controller renvoie `valid_until`).<br>**Rejoué sur 1.0.0** : OK en topologie a ; **en topologie b, aucun primaire ne démarre sur la branche au LSN protégé**. Corrigé sur `ci/branch-at-leased-lsn`, non publié (point 1). |
| **D4** | Supprimer une timeline qui a des enfants ; archivage et coût ? | Suppression **refusée** (412) tant qu'il reste des enfants ; archivage du parent refusé tant qu'un enfant n'est pas archivé. L'archivage est rapide et l'offload automatique. Un compute ne démarre pas sur une timeline archivée. | 412 « Cannot delete timeline which has child timelines » ; 412 « non-archived child timelines ».<br>Archivage d'un enfant : 0,03 à 0,1 s ; retiré de la liste et présent dans `timeline_and_offloaded`.<br>Compute sur archivée : basebackup « timeline is archived ». Désarchivage : 0,33 à 0,44 s, compute prêt 2,1 à 3,5 s plus tard. | `test_d4_delete_parent_and_archival`.<br>`tenant/timeline/delete.rs:496-510`, `tenant.rs:2149-2170`, `page_service.rs:2689-2693`. Via le storage controller, le 412 devient 500 (`service.rs:5304-5317`). | — |
| **E1** | `current_setting('neon.timeline_id')` lisible par un non-superuser, stable au redémarrage, différent par branche ? | **Oui** aux trois. | Rôle non superuser : lecture OK de `timeline_id` et `tenant_id`. Même valeur après `docker restart` et dans un nouveau conteneur. Une branche affiche son propre id. | `test_e_identity.py::test_e1_timeline_id` ; `pgxn/neon/libpagestore.c:1486-1493`. | — |
| **E2** [EXIGENCE] | `SET` / `ALTER SYSTEM` refusés ou sans effet ? `PGC_POSTMASTER` ? | **Oui.** `context = postmaster`. Tout `SET` est refusé. `ALTER SYSTEM` est refusé au non-superuser ; accepté pour `cloud_admin` mais **sans effet** : la valeur est inchangée après reload, dans une nouvelle session et après redémarrage, et `postgresql.auto.conf` est vidé au démarrage. | SET, SET SESSION, `set_config`, ALTER ROLE/DATABASE SET : « cannot be changed without restarting the server ». ALTER SYSTEM (app) : « permission denied ». ALTER SYSTEM (`cloud_admin`) : valeur inchangée partout. | `test_e2_timeline_id_cannot_be_changed`.<br>`libpagestore.c:1486-1493` (`PGC_POSTMASTER`) ; `basebackup.rs:402-417` (`auto.conf` vide) ; `compute.rs:1200-1204` (PGDATA recréé à chaque démarrage). | — |
| **F1** | Détecter la topologie par API ? | **Oui**, par le storage controller : `GET /status` répond (topologie b) ou non (topologie a). Le pageserver seul n'expose pas son `control_plane_api`. | Voir § F1 pour les appels exacts et des exemples de réponses. | `test_f_storcon.py::test_f1_topology_detection_a/_b` ; `storage_controller/src/http.rs:2211` (`/status`), `:956-972` (`/control/v1/node`), `:877-893` (`/control/v1/tenant/:id`). | — |
| **F2** | `/notify-attach` et `/notify-safekeepers` : format, attente, reprises ; que reçoit le compute via `/configure` ; redémarrage ? | **Formats mesurés** (§ F2). Aucun redémarrage de Postgres. Pour un changement de pageserver : simple reload, I0 respecté. Pour un changement de safekeepers : **le walproposer redémarre** à chaque nouvelle liste, et **I0 n'est pas respecté** (1,26 s). | Migration à chaud du pageserver : 0,79 s, 1 `notify-attach`, `/configure` 26 ms, écrivain max 28 ms, 0 erreur.<br>Migration de safekeepers : 3 `notify-safekeepers` (générations 1, 2 conjointe, 3), 2 redémarrages du walproposer, écrivain **max 1 263 ms**.<br>Réponse 500 ou 423 : reprises à 2, 4, 8 puis toutes les 10 s, `migrate` renvoie 408 après 55 s. Réponse 400 : non réessayé, `migrate` renvoie 500, notification renvoyée plus tard. | `test_f2_notify_attach_live_migration`, `test_f2_notify_attach_failures`, `test_f2_notify_safekeepers`.<br>`storage_controller/src/compute_hook.rs:328-358` (formats), `:693-776` (réponses, reprises) ; `reconciler.rs:713-716` (pas de détachement avant notification) ; `pgxn/neon/walproposer_pg.c:428` (FATAL sur changement de liste), `:701` (1 s). | **Non fait** : conception chiffrée au point 4 (6 à 9 jours). |
| **F3** | Sharding : `pageserver_connstring` par shard ; déplacement d'un shard ? | Une URL par shard, dans l'ordre des numéros de shard, plus `shard_stripe_size`. Déplacement et découpage passent par `/configure`, sans redémarrage. | Tenant à 2 shards : `neon.pageserver_connstring = ps1,ps1`, `neon.stripe_size = 2048`. Déplacement du shard 1 : `ps1,ps2`, écrivain max 26 ms. Découpage 2 → 4 en 0,45 s : `ps1,ps2,ps1,ps2`, écrivain max 13 ms. 0 erreur, données intactes. | `test_f3_sharded_tenant` ; `libs/compute_api/src/spec.rs:110-128, 260-319` ; `libpagestore.c:1477-1484` (`PGC_SIGHUP`). | — |
| **F4** | `/configure` : à chaud, ou redémarrage ? Mode « jamais d'auto-suspend » ? | **Jamais de redémarrage.** Les réglages `sighup`/`user` s'appliquent ; les réglages `postmaster` sont **ignorés en silence** (`pending_restart`). `suspend_timeout_seconds` est **obligatoire**, mais `compute_ctl` ne suspend **jamais** lui-même : la suspension est l'affaire du control plane (-1 = jamais, par convention). `/configure` accepte aussi en silence un autre `timeline_id`. | `work_mem` et `statement_timeout` appliqués ; `shared_buffers` et `max_connections` en `pending_restart` ; `/configure` 19 ms, écrivain max 21 ms.<br>Spec sans `suspend_timeout_seconds` : 422. `suspend_timeout_seconds=5` puis 12 s d'inactivité : toujours `running`.<br>Autre `timeline_id` : 200, timeline inchangée. | `test_f4_configure_live`.<br>`compute.rs:2087-2174` (reconfiguration : reload, jamais de redémarrage) ; `spec.rs:208-211` ; `compute.rs:267-302` (validation sans contrôle du changement de timeline). | **Fait, non publié** : 409 sur un changement de `tenant_id`, de `timeline_id` ou de mode (point 3, branche `ci/compute-spec-guards`). |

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
# rejeu de la seconde campagne : images 1.0.0, les deux topologies, v17 puis v18
TAG=1.0.0 python -m pytest -c contract_tests/pytest.ini contract_tests/test_a_fencing.py \
    contract_tests/test_c_slots.py contract_tests/test_d_branches.py \
    -k "fence_timeline or c2_max or c5_drop or d3_protect"
PG_VERSION=18 TAG=1.0.0 python -m pytest ...   # mêmes arguments
# rejeu final : images 1.0.1, toute la suite (les deux topologies doivent tourner), v17 puis v18
TAG=1.0.1 COMPUTE_IMAGE=ghcr.io/owlyglow/compute-node-v17:1.0.1 python -m pytest -c contract_tests/pytest.ini contract_tests/
PG_VERSION=18 TAG=1.0.1 COMPUTE_IMAGE=ghcr.io/owlyglow/compute-node-v18:1.0.1 python -m pytest -c contract_tests/pytest.ini contract_tests/
```

La clôture, C2, C5 et D3 sont paramétrés par topologie (`[a-…]`, `[b-…]`) ; les autres tests ne tournent qu'en topologie a, sauf F1 à F3 (topologie b).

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

Tests de régression de la seconde campagne :

- `test_unconfirmed_commit.py` (point 2, v17 et v18 ; dans `main`) ;
- `test_compute_reconfigure.py::test_cluster_settings_do_not_override_storage_fields`, `::test_configure_refuses_tenant_timeline_or_mode_change`, et trois tests unitaires de `compute_tools` (point 3 ; branche non fusionnée) ;
- `test_branch_at_lease.py::test_primary_on_branch_at_leased_lsn` (correctif D3 ; dans `main`).

## Écarts par rapport à Neon amont

Changements de cette branche, absents de Neon amont :

1. **Mode « fence » de sync-safekeepers et refus de reprendre une timeline** après l'élection d'un autre proposer (aff1b3d19). Il n'y avait pas d'opération de clôture en amont.
2. **`compute_ctl` ne relance plus sync-safekeepers après un crash de Postgres** (9490e49c2). En amont, il le fait toujours pour un primaire.
3. **Moniteur de slots logiques** (b8ff047d4) : la limite de taille fonctionne et `max_snap_files=0` n'est plus un accès hors tableau. En amont, la limite de taille n'avait aucun effet.
4. **Persistance des slots invalidés** (cadf9380a, sous-module PG17 `REL_17_STABLE_neon_persist_invalidated_slots`). En amont, un slot `lost` redevient valide au redémarrage.
5. **`drop_subscriptions_before_start` sur toutes les bases** (249bcd800). En amont, seules les bases de la spec sont traitées, et jamais `postgres`.
6. **Bail de LSN via le storage controller** : la réponse contient `valid_until` (3806d0be7). En amont, elle vaut `null`.

Changements de la seconde campagne :

7. **Commit annulé pendant l'attente des safekeepers** : fin de session au lieu d'un succès (fork PostgreSQL v17 45d48b394, v18 21c2f3688 ; dans `main`). En amont, WARNING et succès.
8. **`compute_ctl`** : les champs dédiés de la spec l'emportent sur `cluster.settings`, et `/configure` refuse un changement d'identité (409). En amont, `cluster.settings` peut écraser les champs dédiés et `/configure` accepte tout. Branche non fusionnée.
9. **Branche à un LSN loué** : le cutoff de GC hérité est plafonné au LSN de départ. En amont, la branche hérite du cutoff de son parent (ligne marquée `FIXME`). Dans `main`.

Écarts de déploiement constatés, déjà présents avant ces travaux :

- **PostgreSQL 17 et 18 sont construits et testés** par la CI depuis 1.0.0 (v19 est construit, sans image publiée). Le correctif des slots invalidés est porté en v18 et v19 ; celui du commit annulé est en v17 et v18 (§ Hors périmètre).
- **Le `docker-compose.yml` du dépôt tourne sans storage controller** (`control_plane_emergency_mode`). La validation des générations n'aboutit jamais (`/validate` en échec permanent). Conséquences :
  - `remote_consistent_lsn_visible` reste à 0/0 ;
  - **les safekeepers ne purgent jamais leur WAL local** ;
  - **les suppressions dans le stockage objet ne sont jamais exécutées** (GC, compaction).

  Cette topologie convient aux tests, pas à un déploiement durable.
- **Le JWKS du `docker-compose.yml` n'est pas du base64 valide** (« Invalid padding »). Les routes authentifiées de `compute_ctl`, dont `/configure` et `/terminate`, y répondent donc 401. Les tests génèrent leur propre clé.

## Risques I0 restants

1. **Migration de safekeepers** : chaque nouvelle liste `neon.safekeepers` fait redémarrer le walproposer, avec un `bgw_restart_time` de 1 s. Une migration envoie deux nouvelles listes (configuration conjointe, puis finale) : pause de commits mesurée à **1,26 s**. Toujours vrai en 1.0.0 ; conception chiffrée au point 4.
2. **`term_bump` ou élection concurrente** sur une timeline vivante : pause d'environ 1 s (1 042 ms mesurés). À n'utiliser que pour clôturer, jamais sur une timeline qu'on veut garder en service.
3. **`detach_ancestor` sur un gros tenant** : le reset arrête puis réattache toutes les timelines du tenant. Mesuré à 120 à 160 ms sur un petit tenant, mais ce temps croît avec le nombre de timelines et de couches. Les lectures du parent qui manquent le cache attendent pendant ce temps. À mesurer sur un tenant de taille réelle avant de compter dessus.
4. **Moniteur de slots** : un consommateur CDC connecté mais en retard au-delà de la limite voit son slot supprimé et sa connexion coupée (SIGTERM). Ce n'est pas une pause du parent, mais c'est une perte de flux.
5. **Arrêt d'un pod** : sur SIGTERM, `compute_ctl` sort immédiatement (`compute_tools/src/bin/compute_ctl.rs:362-366`, `exit(1)`). `compute_ctl` est le PID 1 du conteneur : sa sortie tue Postgres avant que l'arrêt rapide n'ait envoyé le WAL restant aux safekeepers. `docker stop`, `docker restart` ou la suppression d'un pod sont donc des **arrêts brutaux**, équivalents à un crash : pas de checkpoint ni de sync-safekeepers, et tout WAL qu'aucune majorité de safekeepers n'a encore reçu est perdu. Aucun commit acquitté n'est perdu (un commit acquitté a été confirmé par la majorité), mais l'état écrit sans attente l'est : `confirmed_flush` des slots (C3), ou l'invalidation d'un slot (C2, voir le rejeu). Le control plane doit appeler `POST /terminate` avant de supprimer ou de redémarrer un compute : c'est le seul arrêt propre. Évolution suggérée pour une version ultérieure, non entreprise : que `compute_ctl` attende la fin de Postgres sur SIGTERM.
6. **`/configure` accepte en silence un autre `timeline_id`** (1.0.0) : le compute ne change pas de timeline, mais sa spec mémorisée ne correspond plus à ce qu'il sert. Le control plane ne doit jamais s'en servir pour changer de timeline. Corrigé par le point 3 (409), pas encore publié.
7. **`max_slot_wal_keep_size` et le slot du walproposer** — **corrigé dans 1.0.1** (voir la fin de ce point). (1.0.0, v17 et v18 ; seulement si ce paramètre est fixé : il vaut -1, sans limite, par défaut, et rien dans ce dépôt ne le fixe hors des tests) : ce paramètre borne aussi `wal_proposer_slot`, que le walproposer avance jusqu'au LSN confirmé par une majorité de safekeepers. Si une majorité prend plus de retard que cette limite (safekeepers lents ou injoignables pendant une grosse transaction, un chargement en masse ou des écritures non transactionnelles : rien de cela n'attend les safekeepers avant le commit), le checkpoint invalide ce slot et supprime du WAL qu'ils n'ont pas reçu. Le compute ne peut alors **plus jamais** faire confirmer un commit : chaque commit attend sans fin, jusqu'au remplacement du compute, et le WAL au-delà des safekeepers est perdu (rien n'y a été acquitté). Mesuré sur 1.0.0 : `test_c2_walproposer_slot_invalidated` (devenu `test_c2_walproposer_slot_kept`), et deux échecs en CI. Un seul safekeeper en retard ne suffit pas : le slot suit la majorité. Une fois en CI (v18), Postgres s'est même arrêté après le retour des safekeepers, au lieu de rester bloqué ; la cause n'est pas établie (voir le point 1, « C2 en CI »).
   - **À court terme, avec 1.0.0** : ne pas fixer `max_slot_wal_keep_size` sur un compute, ou le fixer bien au-dessus du WAL qu'une transaction ou un chargement peut écrire pendant une panne de safekeepers ; surveiller `wal_status` de `wal_proposer_slot` (`pg_replication_slots`) et alerter dès `unreserved`. Si le slot est `lost`, remplacer le compute.
   - **Correction proposée** : dans le fork PostgreSQL, à deux endroits : ne jamais invalider `wal_proposer_slot` pour cause de WAL retenu (`InvalidatePossiblyObsoleteSlot`, cause `RS_INVAL_WAL_REMOVED`), **et** garder dans `KeepLogSeg()` (`xlog.c`) le WAL à partir du `restart_lsn` de ce slot, car ce calcul plafonne le WAL retenu par le plus ancien des slots, quel qu'il soit (`xlog.c:8213-8221` en v17) : sans ce second changement, les segments seraient supprimés quand même. `max_slot_wal_keep_size` ne bornerait alors que les slots des consommateurs ; contrepartie, `pg_wal` peut dépasser la limite tant qu'une majorité de safekeepers est en retard. **Coût estimé** : environ 1 jour pour v17, puis une demi-journée par version majeure, et une nouvelle publication.
   - **Fait** : cette correction, en v17 (fork 0cfea42e0) et v18 (5c663aa2e ; en v18, le slot échappe aussi à `idle_replication_slot_timeout`), est dans `main` (9371e20d7) et publiée dans 1.0.1. Les autres slots gardent la limite. Contrepartie mesurée : `pg_wal` à 80 Mio pour une limite de 32 Mo pendant que les safekeepers sont coupés, 64 Mio après rattrapage. Surveiller l'espace disque de `pg_wal` pendant une panne de safekeepers.

## Exigences non satisfaites, correction proposée et coût

1. **I0 pendant une migration de safekeepers (F2).** Pause de 1,26 s, au-delà de 1 s.
   - **Correction proposée** : appliquer un changement de `neon.safekeepers` dans le walproposer en cours, sans FATAL : fermer les connexions, reconstruire l'état avec la nouvelle liste, relancer l'élection en quelques dizaines de ms. L'élection en mode conjoint est déjà gérée par le protocole.
   - **Coût** : estimé d'abord à 3 à 5 jours ; réévalué à **6 à 9 jours** après étude du code (point 4 : deux chemins de redémarrage, boucle de diffusion imbriquée, reprise sur erreur à écrire).
   - **À court terme** : le control plane peut planifier ces migrations hors des périodes sensibles. Baisser `bgw_restart_time` n'est pas une option : cela ferait boucler deux computes concurrents l'un contre l'autre.
2. **Commit annulé acquitté mais non durable (A3, condition de A1).** *Corrigé par le point 2 en v17 et v18, publié dans 1.0.0 (c69c542f8).* Un `pg_cancel_backend` pendant l'attente de réplication renvoie un succès avec un WARNING, et la ligne peut manquer après la clôture.
   - **Correction proposée** : dans le fork PostgreSQL, quand `synchronous_standby_names = 'walproposer'`, transformer cette annulation en FATAL (fin de session) plutôt qu'en WARNING. Le client verrait alors une erreur et devrait vérifier l'issue de sa transaction.
   - **Coût** : 1 à 2 jours pour v17 (patch `syncrep.c`, test de régression), puis autant par version majeure.
   - **Sans correctif** : les clients doivent traiter ce WARNING comme un échec.
3. **Déploiement sans storage controller (C1).** Le WAL des safekeepers et le stockage objet ne sont jamais purgés.
   - **Correction proposée** : déployer un storage controller ; la topologie b le fait, sans développement.
   - **Alternative** : une option du pageserver qui valide localement les générations quand il est seul (`control_plane_emergency_mode`). Coût : environ 2 jours, mais cela affaiblit une protection contre le split-brain des pageservers. Non recommandé.

## Synthèse pour l'équipe control plane

### 1. Images publiées

À utiliser : **1.0.1**, construction du commit 9371e20d7a3458eec831bbc7b33eab944b1e9828 (tout 1.0.0, plus le correctif du slot du walproposer).

| Image | Empreinte de l'index (tag `1.0.1`) |
|---|---|
| `ghcr.io/owlyglow/neon` | `sha256:25d8523aa5101f5df81a46023a24760ec947b9bdf5ac0907c9e72d448d9e3352` |
| `ghcr.io/owlyglow/compute-node-v17` | `sha256:16690ba24faeced0ba9a9e34a2a7c69636996901736e12875553656bde765546` |
| `ghcr.io/owlyglow/compute-node-v18` | `sha256:94473f3aeeb1b4a3a8bb0735d1c0594910f90900d0df748cb959d0e656211a64` |

Multi-architecture amd64 + arm64 ; label `org.opencontainers.image.revision` = `9371e20d7a3458eec831bbc7b33eab944b1e9828`, `version` = `1.0.1`. Rejouée : 37 tests de contrat sur 37 en v17 comme en v18.

Construction précédente, 1.0.0 (commit c69c542f865d49a35e15fa3dd906337f6ad3a447, tag `1.0.0` inchangé) : `neon@sha256:8956212de558545ec6c05fd1e8001a53064db7fdba54f79d984308314cedf5ef`, `compute-node-v17@sha256:4fde8ab3c13855c9de8c48a69f4261543bdda4414205dd518951c1b812f30c09`, `compute-node-v18@sha256:3e1b82913b2494640d783062fb9b9130d03dba6cddf376d084836426fd4b6c13`.

Le commit se lit sans démarrer l'image : label `org.opencontainers.image.revision` (`docker buildx imagetools inspect … --format '{{ json .Image }}'`).

Le tag `1.0.0` a été **déplacé deux fois** : de la première construction (ae6ec3348, bogue D3) vers 7cba7c734 (correctif D3), puis vers c69c542f8 (point 2 en v17 et v18), et les images `1.0.0` et `latest` reconstruites à chaque fois. Il n'est donc pas immuable : référencer les images **par empreinte** (`ghcr.io/owlyglow/neon@sha256:…`), et tirer de nouveau toute image `1.0.0` obtenue avant la dernière publication. Les empreintes des deux constructions précédentes sont au § Point 1. `1.0.1` a été publié sous un nouveau tag, sans déplacer `1.0.0`.

**`latest`** désigne désormais la dernière publication (1.0.1) : la CI de `main` ne le réécrit plus (c163975c7, vérifié après le Build and Test de `main` sur 9371e20d7). Référencer quand même les images par empreinte : `latest` bougera à la prochaine publication.

Correctifs contenus dans les images 1.0.1 de 9371e20d7 (tous ceux de 1.0.0, plus le premier de la liste) :

- **Slot du walproposer (risque 7)** : `max_slot_wal_keep_size` ne borne plus `wal_proposer_slot` ; le compute garde le WAL que les safekeepers n'ont pas reçu, et un retard des safekeepers ne bloque plus définitivement les commits (v17 : fork 0cfea42e0 ; v18 : fork 5c663aa2e ; `main` 9371e20d7) ; absent de 1.0.0 ;

- **A1** : opération « clôturer la timeline » (mode fence de sync-safekeepers, refus de reprendre une timeline) et `compute_ctl` qui ne relance plus sync-safekeepers après un crash (aff1b3d19, 9490e49c2) ;
- **A3, point 2** : un commit annulé pendant l'attente des safekeepers n'est plus acquitté ; la session se termine (v17 : e29c849bc, fork 45d48b394 ; v18 : c69c542f8, fork 21c2f3688) ; absent des deux constructions précédentes ;
- **C2** : un slot invalidé le reste après un redémarrage (cadf9380a ; v17 e3cce7ee5, porté en v18) ;
- **C4** : moniteur de slots logiques, limite de taille effective et `max_snap_files = 0` corrigé (b8ff047d4) ;
- **C5** : `drop_subscriptions_before_start` traite toutes les bases, y compris `postgres` (249bcd800) ;
- **D3** : le bail de LSN via le storage controller renvoie `valid_until` (3806d0be7) ;
- **D3, topologie b** : un primaire démarre sur une branche créée à un LSN protégé seulement par un bail (6ae1539a4) ; absent de la première construction ;
- labels `org.opencontainers.image.*` sur les images et l'index.

N'est **pas** dans 1.0.1 : les garde-fous de la spec (point 3). Ils existent seulement sur une branche validée par la CI ; aucune image publiée ne les contient.

### 2. Changements de comportement et de contrat

Dans 1.0.1 (construction de 9371e20d7), nouveau par rapport à 1.0.0 :

- **`max_slot_wal_keep_size` ne borne plus le slot du walproposer** : il ne s'applique plus qu'aux slots des consommateurs (CDC, réplication logique), qui passent toujours `lost` au-delà de la limite. Pendant qu'une majorité de safekeepers est en retard ou injoignable, `pg_wal` peut dépasser la limite (mesuré : 80 Mio pour 32 Mo) ; il redescend après leur rattrapage. Prévoir l'espace disque de `pg_wal` en conséquence. Avec 1.0.0, le même retard rendait le compute définitivement incapable de commiter.

Dans 1.0.0 (construction de c69c542f8), inchangé dans 1.0.1 :

- **Clôturer une timeline** = l'opération documentée au § A1 (`fence.py`), pas un `term_bump`. Avec la topologie b, utiliser la liste de safekeepers et la génération de la timeline (`g#<génération>:<liste>`). Le LSN renvoyé est le dernier LSN commité (A3).
- **Commit annulé (point 2)** : une annulation pendant l'attente des safekeepers (`pg_cancel_backend`, annulation du pilote) termine la session, en v17 comme en v18. Le client reçoit le WARNING « canceling the wait for the safekeepers and terminating connection due to user request », puis une erreur de connexion (« server closed the connection unexpectedly », sans code SQLSTATE), plus jamais un succès. **L'issue de la transaction est inconnue** : elle est déjà commitée localement, devient durable si une majorité de safekeepers la confirme ensuite, et disparaît si le compute est clôturé avant. **Un client ne doit donc pas la rejouer à l'aveugle** : vérifier d'abord son effet (lecture, clé d'idempotence), et désactiver dans le pilote et le pooler toute relance automatique sur perte de connexion pour les transactions non idempotentes.
- **`statement_timeout` et `transaction_timeout` ne bornent pas l'attente des safekeepers** (avant comme après le correctif) : un commit attend la confirmation du quorum, sans succès ni erreur, tant qu'elle manque.
- **`synchronous_commit`** : un client qui le met à `off` ou `local` reçoit un succès sans confirmation des safekeepers. Le réserver aux écritures qu'on accepte de perdre lors d'une clôture.
- **Arrêt d'un compute** : `docker stop`, `docker restart` ou la suppression du pod sont des **arrêts brutaux** : sur SIGTERM, `compute_ctl` (PID 1) sort aussitôt et Postgres meurt avec lui, sans checkpoint, et le WAL que la majorité des safekeepers n'a pas encore reçu est perdu (jamais un commit acquitté, mais par exemple l'invalidation d'un slot, C2). L'arrêt propre passe par `POST /terminate`, à appeler avant de supprimer ou de redémarrer le conteneur.
- **Branche d'un cluster CDC** : `drop_subscriptions_before_start: true` nettoie désormais toutes les bases, avec `skip_pg_catalog_updates: false`. Remettre le drapeau à `false` après le démarrage.
- **Point de branchement sous réplication logique** : les workers d'application commitent en asynchrone. Pour inclure des lignes déjà visibles chez l'abonné, brancher au LSN d'insertion (`pg_current_wal_insert_lsn()`), pas au LSN de flush ; le pageserver attend ce LSN.
- **Branche à un LSN loué (D3)** : un primaire démarre désormais sur une branche créée à un LSN protégé seulement par un bail. Avec la première construction 1.0.0 (ae6ec3348), en topologie b, il ne démarrait pas ; une branche créée ainsi avec la première construction garde un cutoff erroné dans ses métadonnées et **doit être recréée**.
- **Bail de LSN** : la réponse du storage controller contient `valid_until` ; à renouveler avant expiration. Via le storage controller, une branche à un LSN non protégé et un bail demandé sous le cutoff de GC sont refusés en 409 (406 et 500 directement auprès du pageserver).

Avec la branche non publiée du point 3 (à prendre en compte dès qu'une version la contiendra) :

- **`POST /configure`** : un changement de `tenant_id`, de `timeline_id` ou de mode d'un compute en marche est refusé par **409 Conflict** avec un message explicite, au lieu d'être accepté en silence. Pour changer de timeline : démarrer un nouveau compute ; pour promouvoir un réplica : `/promote`.
- **`cluster.settings`** : `neon.safekeepers`, `neon.pageserver_connstring`, `neon.stripe_size`, `neon.tenant_id` et `neon.timeline_id` y sont ignorés quand le champ dédié de la spec est renseigné, avec un avertissement dans le journal de `compute_ctl`. Sans champ dédié, ils s'appliquent comme avant.

Inchangé :

- **Migration de safekeepers (F2)** : environ 1,3 s sans commit par migration (deux redémarrages du walproposer). I0 n'est pas respecté ; planifier ces migrations hors des périodes sensibles. Les commits attendent, ils ne sont pas perdus.

### 3. Non fait ou non vérifié

- **Point 4 non fait** : seule la conception chiffrée est livrée (6 à 9 jours, risque moyen à élevé). Aucune mesure des 10 migrations sous écriture continue.
- **Point 3 non fusionné** dans `main` et non publié : rebasé sur 7cba7c734 (561f6f1cc), il attend l'accord du responsable du dépôt et une CI entièrement verte (job macOS arrêté par la limite d'une heure pendant la sauvegarde du cache, après une construction et un contrôle des avertissements réussis).
- **Tests de contrat de cette campagne non fusionnés** : les topologies a et b pour la clôture, C2, C5 et D3, l'attente des safekeepers dans C2 et `test_c2_walproposer_slot_kept` sont sur `ci/walproposer-slot-test` (`main` + tests, CI de contrat verte), pas dans `main` ; leur fusion est à décider. Le correctif du slot du walproposer n'est **pas porté en v19**.
- **Aucune PR ouverte** (pas d'accès à l'API GitHub depuis l'environnement de travail) : une branche par sujet, CI sur le commit exact.
- **Course du test d'extensions** (`ci/ext-upgrade-branch-lsn`, b0c420eaf) : non fusionnée. Le test corrigé passe sur les deux jobs v17 ; la CI reste rouge sur un test d'isolation de `pg_ivm` (`create_insert2`, verrou de vue matérialisée), sans lien avec ce correctif.
- **Point 2, limites** : non couverts par un test, les transactions préparées et les workers d'arrière-plan annulés pendant leur commit ; **v19** : non porté, non vérifié.
- **v19** : aucune image publiée ; rien n'a été rejoué en v19.
- **Rejeu** : uniquement sur un poste macOS (Docker Desktop, arm64) ; l'image amd64 n'a été vérifiée que par ses labels. Sur la construction de c69c542f8 : la clôture, A3, C2 et C5 (22 sur 22, en topologies a et b, v17 et v18) ; D1 à D4 ont été rejoués sur la construction de 7cba7c734 (15 sur 15), et c69c542f8 n'a changé depuis que l'attente des safekeepers dans Postgres et des tests.
- **Topologie b** : la clôture, C2, C5 et D3 y sont rejoués ; les autres tests de contrat (B, C1, C3, C4, C6, D1, D2, D4, E) ne tournent qu'en topologie a.
- **Images CI** : celles des branches (par exemple `compute-node-v17:51129783496`, `neon:51539674106`) ont servi à des mesures ; ce ne sont pas des livrables.
