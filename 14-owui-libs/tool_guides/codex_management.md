---
domain_id: codex_management
version: 6.69.0.1
updated_at: 2026-12-27
name: Gestionnaire Documentaire & Versionnement Git (ECHO Codex)
description: Création, édition directe ou assistée, gestion d'arborescence (dossiers, déplacement/renommage), transferts inter-workspaces sécurisés, suppression contrôlée, lecture paginée/historique, recherche récursive/temporelle et versionnement Git sur main, plans, generated et sandbox.
tools: [create_codex, edit_codex, create_codex_directory, move_codex, transfer_codex, delete_codex, read_codex, restore_codex, search_codex, summarize_codex, list_codex, history_codex, open_codex_ui]
keywords: [codex, codex_main, document, file, fichier, git, commit, version, diff, workspace, plans, generated, sandbox, multi_chat, target_chat_id, source_chat_id, read_only, urn, binary, is_binary, binary_content_omitted, pagination, has_more, next_start_line, folder, directory, dossier, repertoire, mkdir, sous_dossier, rename, move, copy, promote, restore, history, search, list, transfer, delete, renommer, deplacer, copier, promouvoir, recursive, overwrite, files, browserviews, skipped_entries, concurrent_modification_conflict, file_too_large_for_assisted_edit, output_truncated_max_tokens, truncated_lines]
quickstarts:
  create_codex: create_codex(filename, content, workspace='main'|'sandbox', ...) — crée un fichier Codex.
  edit_codex: edit_codex(filename, new_content=None, instructions=None, workspace='main'|'sandbox', ...) — édite un fichier (direct ou assisté).
  create_codex_directory: create_codex_directory(path, workspace='main'|'sandbox') — crée une arborescence de dossiers.
  move_codex: move_codex(source_path, destination_path, workspace='main'|'sandbox', overwrite=False, ...) — déplace ou renomme intra-workspace.
  transfer_codex: transfer_codex(source_path, source_workspace, destination_workspace, mode='copy'|'move', ...) — copie ou déplace inter-workspaces/chats.
  delete_codex: delete_codex(filename, workspace='main'|'sandbox', recursive=False) — supprime un fichier ou dossier.
  read_codex: read_codex(filename, start_line=None, end_line=None, commit_hash=None, workspace='main', target_chat_id=None) — lit un fichier paginé.
  restore_codex: restore_codex(filename, commit_hash, workspace='main') — restaure une révision Git antérieure.
  search_codex: search_codex(query, target_paths=None, is_regex=False, trace_history=False, workspace='main') — recherche texte/regex ou historique Git.
  summarize_codex: summarize_codex(filename, workspace='main') — synthétise un fichier volumineux via MODEL_APOLLO.
  list_codex: list_codex(workspace='main', path='', recursive=False, target_chat_id=None) — liste fichiers et dossiers.
  history_codex: history_codex(filename=None, limit=20, workspace='main') — affiche l'historique des commits Git.
  open_codex_ui: open_codex_ui(filename, commit_hash=None, workspace='main', target_chat_id=None, show_file_explorer=False) — ouvre l'onglet HUD Codex (explorateur fermé par défaut).
---

# MANUEL OPÉRATIONNEL : ECHO CODEX (`codex_management`)

## 1. ARCHITECTURE MULTI-WORKSPACES, SÉCURITÉ & REGISTRE
Le Codex ECHO gère des fichiers texte, code et médias répartis en 4 espaces de travail et synchronisés avec le Registre Unifié :
- **Séparation des Espaces (`workspace: Literal["main", "plans", "generated", "sandbox"] = "main"`)** :
  - `"main"` (Défaut, versionné Git, indexé dans le Registre Unifié, écriture ouverte, `resource_type="codex"`) : Espace principal de la session pour les documents, architectures et livrables destinés à L'Utilisateur.
  - `"plans"` (Versionné Git, indexé dans le Registre Unifié, **lecture seule directe**, `resource_type="plan"`) : Espace dédié aux plans stratégiques (`{plan_id}_{slug}.md`) et listes de tâches (`tasks_{plan_id}_{slug}.md`). L'écriture et la suppression passent exclusivement par `manage_plan` et `manage_tasks` (`create_codex`/`edit_codex` renvoient `workspace_read_only` sur `plans`/`generated`, tandis que `delete_codex`, `create_codex_directory` et `move_codex` contraignent strictement `workspace` à `Literal["main", "sandbox"]`).
  - `"generated"` (Versionné Git, indexé dans le Registre Unifié, **lecture seule directe**, `resource_type="generated"`) : Espace dédié aux médias générés (images `<nom_court>.png` versionnées par essai et retouche via `generate_image`).
  - `"sandbox"` (Non versionné, non indexé dans le Registre Unifié, monté `rw` en exécution, écriture ouverte) : Espace de travail technique isolé utilisé pour écrire et exécuter les scripts `.py`, `.js`, `.ts`, `.go` et `.sh` via `manage_sandbox`. Sous un Sous-Agent (`sub_sid`), la création (`create_codex`, `create_codex_directory`, destination `transfer_codex`) est isolée sous `sandbox/<sub_sid>/`, tandis que `read_codex`, `edit_codex`, `summarize_codex` et `delete_codex` résolvent prioritairement `sandbox/<sub_sid>/<fichier>` puis se replient sur un fichier existant à la racine `sandbox/<fichier>` (et le Sous-Agent PEUT lire directement les fichiers d'un pair via `read_codex(filename="<peer_sid>/<fichier>", workspace="sandbox")` ou `list_codex(workspace="sandbox", path="<peer_sid>")`). Pour un membre de Phalange ou Cohorte (`group_id` en `phx_*`), les chemins `<group_id>/...` sont routés automatiquement sans préfixation `sub_sid` en lecture comme en écriture (`notes/<sub_sid>.md`, `shared/`), tandis que l'écriture/suppression dans tout autre dossier `phx_*` est bloquée, et l'écriture/suppression/création de dossier/transfert d'un Sous-Agent dans le dossier privé `<peer_sid>/` d'un pair connu est bloquée (`error_code="invalid_path"`).
  - `"files"` : Source de session externe en lecture seule (fichiers téléversés), utilisable en copie vers `"main"` ou `"sandbox"` via `transfer_codex` (copie du fichier régulier cible). Les espaces `"plans"` et `"browserviews"` ne peuvent être ni copiés ni déplacés via `transfer_codex`.
- **Sécurité d'Arborescence** : La profondeur maximale de chemin est bornée à **`16 segments max`**. Les chemins ciblant `.git`, `.tmp` (également réservé dans `sandbox`), les traversées `..`, les octets nuls et tous les liens symboliques (symlinks interdits dans les 4 espaces Codex) sont **ABSOLUMENT INTERDITS**.
- **Navigation Transverse Multi-Chat (Lecture Seule)** :
  - Le Modèle PEUT explorer et lire les fichiers de n'importe quelle autre conversation du même Utilisateur sans quitter la session active.
  - **Invariant Inviolable (Read-Only & Canal)** : Toute consultation d'une conversation distante (`target_chat_id != current_chat_id`) s'effectue strictement en lecture seule (aucune action mutative ni injection dans le Registre Unifié de la session active) ; en Canal (`Écho #0`), `target_chat_id` différent du canal courant est interdit (`error_code="invalid_or_forbidden_chat"`).
- **Guidage UI (`Codex & Fichiers`)** :
  - L'Utilisateur peut exporter un espace complet en archive via le bouton **`Exporter (.zip)`** (`Main`, `Sandbox`, `Generated`), envoyer tout bloc de code du chat dans `Main` via **`Envoyer au Codex`**, ou retirer un fichier attaché via **`Détacher de la conversation`** dans **`Files [LECTURE SEULE]`**.
  - Sur les espaces versionnés (`Main`, `Plans`, `Generated`), la barre chronologique basse (**`◀`** / **`▶`**, **`Revenir au présent`**, **`Restaurer`**) permet de parcourir et restaurer les révisions.

---

## 2. CRÉATION, ÉDITION, ARBORESCENCE, TRANSFERTS & OUVERTURE VISUELLE

### 2.1 Création : `create_codex`
- Crée un nouveau fichier (`filename`, `content`, `language=None`, `commit_message=None`, `workspace="main"` ; versionné sur `main`, disque seul sur `sandbox`) dans le Codex de la conversation courante.
- **Contrainte d'unicité** : Si `filename` existe déjà dans le `workspace` cible, `create_codex` renvoie une erreur. Le Modèle **DOIT** alors utiliser `edit_codex`. En cas de collision avec un dossier existant, `error_code="path_conflict"` est retourné.
- Le Modèle DOIT vérifier l'absence de collision préalable via `query_registry(resource_type="codex")` ou `list_codex(workspace=...)`.

### 2.2 Édition : `edit_codex`
- Signature : `edit_codex(filename, new_content=None, instructions=None, commit_message=None, workspace="main")`.
- **CONTRAINTE CRITIQUE D'EXCLUSIVITÉ MUTUELLE** : Les paramètres `new_content` et `instructions` sont **strictement mutuellement exclusifs**. Le Modèle DOIT fournir l'un **OU** l'autre, et il est **ABSOLUMENT INTERDIT** de fournir les deux simultanément :
  1. **Mode Remplacement Direct (`new_content="..."`, `instructions=None`)** : Remplace immédiatement l'intégralité du fichier par `new_content` et crée un commit Git sur `main` (latence nulle). À utiliser pour les fichiers courts ou entièrement régénérés.
  2. **Mode Édition Assistée (`instructions="...", new_content=None`)** : Délègue la modification chirurgicale du fichier existant à un Sous-Agent éditeur (piloté par la Vanne d'**`ECHO - Éditeur Codex`**, qui attend un **modèle nu** sans suffixe `:level` et s'exécute au niveau nominal `high` sous `MODEL_APOLLO` par défaut) qui applique les `instructions` sur le document complet et commite le résultat. À utiliser pour modifier une section précise d'un long fichier sans réécrire tout le contenu :
     - Ne jamais altérer les jetons de masquage Base64 (rejet sans modification avec `error_code="corrupted_base64_placeholder"`), et relire le fichier avant réessai en cas de `error_code="concurrent_modification_conflict"`.
     - Au-delà de `131 072` caractères (`128 Ko` hors Base64), `edit_codex(instructions=...)` refuse en pré-vol (`error_code="file_too_large_for_assisted_edit"`) : Le Modèle DOIT alors éditer le fichier par script Python via `manage_sandbox` dans `workspace="sandbox"` (après copie via `transfer_codex` si nécessaire) puis promouvoir le résultat via `transfer_codex`.
     - Toute sortie tronquée (`finishReason="MAX_TOKENS"`, `error_code="output_truncated_max_tokens"`) est rejetée sans modifier le fichier Git.
- **Restriction Binaire** : L'édition assistée par instructions est formellement refusée sur les fichiers binaires (`error_code="binary_edit_not_supported"`).

### 2.3 Arborescence & Réorganisation Intra-Workspace
- **`create_codex_directory(path, workspace="main")`** :
  - Crée un dossier et ses sous-dossiers parents manquants dans `main` ou `sandbox`.
  - Opération idempotente : retourne `already_existed: True` si le dossier existe déjà, ou `error_code="path_conflict"` si un fichier occupe le chemin cible.
  - Aucun fichier factice `.gitkeep`, aucun commit Git vide et aucune entrée factice dans le Registre Unifié ne sont créés.
- **`move_codex(source_path, destination_path, workspace="main", overwrite=False, commit_message=None)`** :
  - Renomme ou déplace un fichier ou un dossier entier **exclusivement à l'intérieur d'un même espace (`main` ou `sandbox`)**.
  - Crée automatiquement les dossiers parents manquants de `destination_path` et interdit l'auto-imbrication (`dir -> dir/sub`).
  - Limite `overwrite=True` aux collisions `fichier -> fichier` (`error_code="path_conflict"` si un dossier est impliqué côté source ou destination).
  - Génère 1 commit Git sur `main` (sauf pour un dossier vide) et met à jour atomiquement le Registre Unifié en préservant `message_id`, `summary`, `mime` et les éventuelles métadonnées d'uploads.

### 2.4 Transferts Inter-Workspaces & Inter-Chat (`transfer_codex`)
- **`transfer_codex(source_path, source_workspace, destination_workspace, destination_path=None, mode="copy", overwrite=False, commit_message=None, source_chat_id=None)`** :
  - **Sources autorisées** : `main`, `generated`, `sandbox`, `files` (`plans` et `browserviews` interdits en copie comme en déplacement).
  - **Destinations autorisées** : `main`, `sandbox`. La destination reçoit toujours un fichier régulier (déréférencement de la cible Vault pour `files`).
  - **`mode="move"`** : **exclusivement `sandbox -> main` en local** (interdit en inter-chat et interdit sur `main -> sandbox`). Supprime de `sandbox` uniquement les fichiers effectivement transférés et les sous-dossiers devenus vides, en conservant les éléments ignorés dans `sandbox`.
  - **`mode="copy"` en local** : inter-workspaces uniquement (`source_workspace != destination_workspace`, incluant `generated` et `files` vers `main` ou `sandbox`). Un appel local avec `source_workspace == destination_workspace` est refusé (`error_code="intra_workspace_forbidden"` -> Le Modèle DOIT utiliser `move_codex`).
  - **`mode="copy"` en inter-chat (`source_chat_id="<chat_id>"`)** : lecture seule stricte sur la conversation source, copie autorisée depuis `main`, `generated`, `sandbox` ou `files` vers `main` ou `sandbox` du chat courant (y compris `main -> main` et `sandbox -> sandbox`). Tout `source_chat_id` invalide ou interdit (y compris en Canal) est rejeté avec `error_code="invalid_or_forbidden_chat"`.
  - **Invariants & Quotas** :
    - L'usage de `transfer_codex` vers `main` comme SAS de transit temporaire entre sous-agents est **ABSOLUMENT INTERDIT** (un Sous-Agent DOIT lire les productions d'un pair directement dans `workspace="sandbox"` via `<peer_sid>/<fichier>`, ou partager les livrables de son groupe via `<group_id>/...` pour un `phx_*`, l'écriture/suppression dans un autre `phx_*` étant bloquée).
    - Filtre automatiquement les entrées exclues (`.git`, `.venv`, `venv`, `node_modules`, `__pycache__`, `.tmp` et fichiers cachés `.*`) qui sont restituées dans `skipped_entries`.
    - Quotas de destination `main` : maximum `500` fichiers, `50 Mio` par fichier et `256 Mio` cumulés (`error_code="quota_exceeded"` en cas de dépassement).
    - Quotas de destination `sandbox` : maximum `500` fichiers, `3 Gio` par fichier et `3 Gio` cumulés (`error_code="quota_exceeded"` en cas de dépassement).
    - Pour `files`, `source_path` accepte un chemin relatif ou l'`id`/`name` exact issu de `query_registry`.

### 2.5 Ouverture de l'Onglet Codex : `open_codex_ui`
- Signature : `open_codex_ui(filename, commit_hash=None, workspace="main", target_chat_id=None, show_file_explorer=False)`.
- Déclenche l'ouverture asynchrone de l'onglet natif `Codex & Fichiers` dans l'interface de L'Utilisateur sur le fichier `filename` du workspace local ou distant (`target_chat_id`).
- Si `target_chat_id` est spécifié (`target_chat_id != current_chat_id`), l'onglet bascule sur la conversation distante en lecture seule.
- Si `commit_hash` est fourni, l'onglet charge l'état historique exact du fichier à cette révision Git.
- Si `show_file_explorer=False` (défaut), la colonne explorateur de fichiers est fermée à l'ouverture. Si `show_file_explorer=True`, la colonne est ouverte explicitement (même si elle était déjà fermée ou si le panneau est inférieur à `480 px`).
- **RÈGLE DE PARCIMONIE** : Le Modèle DOIT appeler `open_codex_ui` **UNIQUEMENT** si L'Utilisateur en a fait la demande expresse, ou si une relecture visuelle immédiate par L'Utilisateur d'un livrable créé ou modifié est indispensable. Il est ABSOLUMENT INTERDIT d'appeler cet outil depuis un Sous-Agent headless.
- **NATURE DE L'OUTIL** : `open_codex_ui` assure l'affichage dans l'onglet natif `Codex & Fichiers` (éditeur de code, visionneuse hexadécimale et prévisualisation documentaire Markdown, HTML statique, SVG, images). Pour déployer et exécuter une interface applicative interactive communicante, Le Modèle DOIT utiliser `manage_sandbox` avec `echo_monitor` (voir guide `code_and_files`).

---

## 3. LECTURE, RECHERCHE, MULTI-CHAT & VOYAGE TEMPOREL GIT

### 3.1 Lecture, Synthèse et Inventaire Multi-Chat
- **`list_other_chats_ids()` (`generalist` / `ui_conversations`) vs `list_ui_chats`** :
  - `list_other_chats_ids()` (exposé dans le pack `generalist` / domaine `ui_conversations`) inventorie uniquement les autres conversations de L'Utilisateur **possédant déjà des fichiers dans un espace Codex** (`main`, `plans`, `generated`, `sandbox`), en retournant `chat_id`, titre et compteurs de fichiers (conversation courante exclue) — à utiliser en amont de `list_codex(target_chat_id=...)`, `read_codex(target_chat_id=...)` et `transfer_codex(..., source_chat_id=...)`.
  - Pour rechercher n'importe quelle conversation par titre, contenu, dossier, étiquette ou état d'exécution, Le Modèle DOIT utiliser `list_ui_chats` (`ui_conversations`).
- `list_codex(workspace="main", path="", recursive=False, target_chat_id=None)` :
  - **Local (`target_chat_id=None`)** ou **Chat distant (`target_chat_id="..."`, lecture seule)** : explore la racine ou un sous-dossier `path` avec option `recursive=True`. Chaque appel est plafonné à `200` entrées (indicateur `truncated` dans la sortie structurée).
- `read_codex(filename, start_line=None, end_line=None, commit_hash=None, workspace="main", target_chat_id=None)` :
  - Lit le contenu d'un fichier du workspace local ou d'un chat distant (`target_chat_id`).
  - Si `commit_hash` est fourni, lit l'état exact du fichier à ce commit sans impacter HEAD.
  - **Pagination Bornée Unifiée (`HEAD` & `commit_hash`)** : Chaque appel retourne au plus `1024` lignes et `65 536` octets (64 Kio) via `start_line` et `end_line`. Le retour inclut `total_lines`, `has_more`, `next_start_line` (et retourne un statut `"warning"` si `start_line > total_lines`). Si une ligne unique dépasse à elle seule `65 536` octets (ex. ligne minifiée ou Base64), elle est tronquée proprement en UTF-8 Head+Tail (`truncated_lines` dans `status`) tout en avançant `next_start_line` à la ligne suivante.
  - **Traitement des Fichiers Binaires** : Interception automatique de tout fichier non textuel (images, audio/vidéo, PDF compilés, archives, exécutables, bases SQLite). Le contenu brut est omis (`status="warning"`, `error_code="binary_content_omitted"`) avec restitution des métadonnées (`mime`, `size_bytes`). Le Modèle **DOIT** s'abstenir de lire un binaire sous forme textuelle, et **DOIT** mobiliser `consult_multimedia_file` ou `show_image_to_user` pour les médias, ou un script Python via `manage_sandbox` / `open_codex_ui` pour tout autre fichier binaire.
- `summarize_codex(filename, workspace="main")` :
  - Génère un résumé technique structuré d'un fichier volumineux via `MODEL_APOLLO` pour économiser le contexte du Modèle principal (résout prioritairement `<sub_sid>/` en sandbox sous-agent).
  - **Restriction Binaire** : La synthèse textuelle est non applicable aux fichiers binaires (`error_code="binary_summary_not_supported"`). Le Modèle DOIT utiliser `consult_multimedia_file` (si image/audio/vidéo) ou un script dédié via `manage_sandbox`.

### 3.2 Recherche Spatiale / Temporelle & Restauration
- `search_codex(query, target_paths=None, is_regex=False, commit_hash=None, trace_history=False, history_depth=50, workspace="main")` :
  - **Mode Spatial (`trace_history=False`, défaut)** : Parcourt récursivement tous les sous-dossiers et recherche `query` (chaîne ou regex si `is_regex=True`, plafonné à `50` occurrences par fichier) dans les fichiers actuels (ou au commit `commit_hash`), avec filtrage optionnel par chemins normalisés `target_paths=["dossier/fichier.py"]`.
  - **Mode Voyage Temporel / Pickaxe (`trace_history=True`)** : Parcourt récursivement l'arborescence et l'historique Git (jusqu'à `history_depth=50` commits par défaut) et retourne tous les diffs (`+` / `-`) où le motif `query` (recherche littérale uniquement) a été ajouté ou supprimé (0 commit en `sandbox`).
- `history_codex(filename=None, limit=20, workspace="main")` :
  - Liste l'historique des commits Git (`hash`, message, date) globalement ou filtré sur `filename` (`limit=20` par défaut ; Le Modèle DOIT borner `limit <= 100`).
- `restore_codex(filename, commit_hash, workspace="main")` :
  - Restaure `filename` à l'état exact du commit `commit_hash` en créant un nouveau commit de restauration (**uniquement autorisé sur `workspace="main"`**).
  - **Exclusion des espaces non versionnés** : Tout appel sur un espace non versionné (`sandbox`) est refusé avec `error_code="workspace_not_versioned"`.
- `delete_codex(filename, workspace="main", recursive=False)` :
  - Supprime un fichier ou un dossier vide dans `main` ou `sandbox`.
  - Exige `recursive=True` pour supprimer un dossier non vide (`error_code="directory_not_empty"` sinon).
  - Purge récursivement le Registre Unifié dans `main` tout en préservant les éventuels fichiers téléversés liés à la session.

---

## 4. PROTOCOLE DÉTERMINISTE DE CITATION URN

Toute référence à un fichier Codex dans la réponse textuelle du Modèle DOIT adopter la syntaxe canonique stricte :
`[libellé](codex:<current|chat_id>:<main|plans|generated|sandbox>/chemin_relatif)`

- **`CHAT_SCOPE`** : `'current'` (session active) ou `<chat_id>` (UUID d'une autre conversation découvert via `list_other_chats_ids`).
- **`WORKSPACE`** : `'main'`, `'plans'`, `'generated'` ou `'sandbox'`.
- **`CHEMIN_RELATIF`** : Chemin POSIX normalisé sans barre oblique initiale ni `./` ou `../` (ex: `rapport.md`, `src/utils.py`).
- **Interdictions formelles** : Il est ABSOLUMENT INTERDIT d'émettre des schémas `codex://...`, `file://...` ou des ancres brutes `#codex:...`.

### Exemples Concrets
- Livrable session active (`main`) : `[Rapport d'Audit](codex:current:main/rapport_audit.md)`
- Plan stratégique (`plans`) : `[Plan Migration](codex:current:plans/plan-173000_migration.md)`
- Image générée (`generated`) : `[Chat Astronaute](codex:current:generated/chat_astro.png)`
- Script session active (`sandbox`) : `[Pipeline Test](codex:current:sandbox/test_etl.py)`
- Session distante (Multi-Chat) : `[Spécification](codex:b8f1d3c0-7e2a:main/specs.md)`
