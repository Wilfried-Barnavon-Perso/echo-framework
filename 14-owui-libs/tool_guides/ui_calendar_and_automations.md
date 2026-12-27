---
domain_id: ui_calendar_and_automations
version: 6.69.0.1
updated_at: 2026-12-27
name: Agenda de l'Interface Utilisateur, Automatisations CRON (RRULE), Saisie Interactive, Tâches UI & Lecture des Sorties Délestées
description: Gestion complète du calendrier de l'Interface Utilisateur (manage_ui_calendar), programmation de tâches de fond CRON (manage_ui_automations, syntaxe RRULE iCalendar), ask_user_input, wait_timer, gestion unifiée des tâches et checklists UI (manage_tasks), activation dynamique de packs d'outils (activate_tool_packs) et exploitation paginée/purge des sorties d'outils délestées (read_tool_output, delete_tool_output).
tools: [manage_ui_calendar, manage_ui_automations, ask_user_input, wait_timer, manage_tasks, activate_tool_packs, read_tool_output, delete_tool_output]
keywords: [calendar, calendrier, agenda, event, événement, appointment, rendez-vous, reminder, rappel, automation, schedule, cron, rrule, dtstart, persistent_chat, existing_chat, new_chat, timer, temporisation, user_input, checklist, ui_task, tools_output, output_id, truncated, spillover, délestage]
---

# MANUEL OPÉRATIONNEL : AGENDA UI, AUTOMATISATIONS CRON & INTERACTIONS (`ui_calendar_and_automations`)

## 1. GESTION DE L'AGENDA DE L'INTERFACE UTILISATEUR (`manage_ui_calendar`)
Toutes les dates DOIVENT être alignées sur la référence temporelle `<artifact id="AEC_temporalite">`.
- **Accès UI** : L'Utilisateur accède à **`Calendrier`** et **`Automatisations`** depuis le Menu utilisateur en bas à gauche (épinglables en haut de barre latérale par **`Shift` + clic**), ou via **`...` → `Planifier une automatisation`** sur une conversation.
- **Format attendu pour `start` et `end`** : Chaîne ISO 8601 (ex: `"2026-10-25T14:00:00Z"`) ou `"YYYY-MM-DD HH:MM"`.
- **Contrainte chronologique stricte (`end >= start`)** : Le Système vérifie `end >= start` sur `list`, `create` et `update` (y compris vis-à-vis de la borne existante lors d'une modification partielle d'un événement). Tout format invalide ou incohérence chronologique lève une erreur immédiate.
- **Signature unifiée** : `manage_ui_calendar(action="list"|"read"|"create"|"update"|"delete", event_ids=None, query="", start=None, end=None, limit=30, title=None, description=None, location=None, all_day=None, is_cancelled=None, reminder_minutes=None)` *(défaut `action="list"`)*.
- **Paramètre `event_ids`** : Accepte un identifiant unique (`str`), une chaîne CSV d'identifiants séparés par des virgules ou une liste `list[str]` (`1..N` pour `read` et `delete`, exactement `1` pour `update`).

### 1.1 Actions disponibles
- **`action="list"`** : Liste ou recherche d'événements par mot-clé (`query` dans titre, description, lieu) et bornes temporelles `start` / `end` (défaut `limit=30`) pour vérifier les disponibilités ou récupérer les `event_id` avant lecture/modification/suppression.
- **`action="read"`** : Retourne l'intégralité des métadonnées de chaque événement ciblé par `event_ids` (`title`, `description`, `start`, `end`, `all_day`, `rrule`, `location`, `color`, `reminder_minutes`, `is_cancelled`, `attendees`). **REQUIS** pour auditer un événement avant mise à jour.
- **`action="create"`** : Crée un nouvel événement dans l'agenda (`title`, `description`, `start`, `end`, `location`) en supportant directement `all_day` et `reminder_minutes` en un seul appel.
- **`action="update"`** : Met à jour l'événement unique désigné par `event_ids`. Seuls les paramètres non-`None` sont modifiés ; les champs omis conservent leur valeur existante. `reminder_minutes` fixe le délai en minutes avant l'événement (`0` pour l'heure pile, `-1` pour désactiver).
- **`action="delete"`** : Supprime définitivement le ou les événements désignés par `event_ids`.

---

## 2. AUTOMATISATIONS & TÂCHES DE FOND CRON (`manage_ui_automations`)
Les automatisations programment l'exécution autonome d'un `prompt` par Le Modèle principal sans opérateur interactif :
- **RÈGLE CRITIQUE D'AUTONOMIE CRON (`headless_forbidden`)** : Lors d'un déclenchement planifié sans humain, tout outil interactif ou d'ouverture de terminal (`ask_user_input`, `manage_identity`, `manage_skills(action="delete")`, `delegate_to_new_chat`, `manage_terminal(action="open"|"exec")`, `manage_sftp`) échoue systématiquement en `headless_forbidden`. En revanche, `manage_tasks` reste autorisé en automatisation CRON (interdit uniquement en Sous-Agent). Le `prompt` programmé **DOIT être 100 % autonome** (aucune question à L'Utilisateur, aucune attente de confirmation ou de déverrouillage).
- **Run terminé ≠ livrable produit** : La complétion technique d'un déclenchement ne prouve pas que le livrable attendu existe (un outil peut échouer en `headless_forbidden` ou la cible ne pas être écrite). Tout `prompt` d'automatisation produisant un livrable externe (rapport daté, fichier, message) DOIT nommer **un livrable concret unique** vérifiable.
- **Fuseau horaire IANA explicite** : Aligner `DTSTART` et la confirmation utilisateur sur le fuseau IANA issu de `<artifact id="AEC_temporalite">` (ex. `Europe/Paris`), jamais sur une abréviation ambiguë ni un offset fixe ignorant les changements d'heure.
- **Prudence de statut** : Le Modèle NE DOIT JAMAIS affirmer qu'une automatisation « est active » ou « s'exécutera à X » tant qu'elle est en pause (`is_active=False`).
- **Signature unifiée** : `manage_ui_automations(action="list"|"read"|"create"|"update"|"toggle"|"delete", automation_ids=None, name=None, prompt=None, rrule=None, target_folder_name=None, target_mode=None, target_chat_id=None, query="", limit=30)` *(défaut `action="list"`)*.
- **Paramètre `automation_ids`** : Accepte `str` (ou CSV) ou `list[str]` (`1..N` pour `read`, `toggle` et `delete`, exactement `1` pour `update`).

### 2.0 Modes de ciblage, File d'attente & Coalescing
Trois modes de ciblage (`target_mode`) mutuellement exclusifs sont disponibles :
- **`new_chat`** *(défaut)* : Chaque déclenchement crée un nouveau chat dans `target_folder_name` (créé automatiquement s'il n'existe pas). `target_chat_id` DOIT être omis.
- **`existing_chat`** : Exécute les déclenchements dans une conversation existante précise (`target_chat_id` **REQUIS** : UUID d'une conversation existante, ou `"current"` pour cibler la conversation active hors chat temporaire `local:`). Aucun dossier n'est utilisé (`target_folder_name` ignoré). Si le chat cible est supprimé, l'automatisation est automatiquement mise en pause (`is_active=False`).
- **`persistent_chat`** : Crée automatiquement un chat dédié unique lors du premier déclenchement (dans `target_folder_name`) puis réutilise ce même chat pour tous les déclenchements suivants (**INTERDIT** de lui passer un `target_chat_id` existant : utiliser `existing_chat` pour cela). En cas de suppression ultérieure du chat dédié, l'automatisation est mise en pause.
- **Coalescing par `automation_id`** : Un déclenchement ne s'exécute pas en parallèle de lui-même. Si un run est déjà en cours, les déclenchements suivants sont mis en file d'attente et fusionnés (coalescing) jusqu'à 3 heures (`10 800 s`) avant expiration.
- **Guidage UI — Destination `Canal`** : Le Maître d'un canal peut planifier une automatisation directement depuis le menu **`...` → `Planifier une automatisation`** en en-tête de canal (ou choisir la destination **`Canal`** dans **`Automatisations`**) ; l'historique affiche **`Voir le canal`** (ou **`Canal cible supprimé`** si le salon a été supprimé).

### 2.1 Règles Strictes de Syntaxe `rrule` (iCalendar RFC 5545)
L'argument `rrule` dans `action="create"` et `action="update"` **DOIT IMPÉRATIVEMENT** être une chaîne iCalendar valide (et **NON** une expression cron Unix à 5 étoiles) :
- **RÈGLE CRITIQUE** : Si `COUNT` est spécifié (ex: exécution unique `COUNT=1`), la clause `DTSTART:YYYYMMDDTHHMMSS` (séparée par un saut de ligne `\n`) est **OBLIGATOIRE**.
- **Modèles de syntaxe `rrule` certifiés** :
  - Exécution unique à une date/heure précise : `"DTSTART:20261025T140000\nRRULE:FREQ=DAILY;COUNT=1"`
  - Tous les jours à 09h00 : `"DTSTART:20261022T090000\nRRULE:FREQ=DAILY"`
  - Du lundi au vendredi à 08h30 : `"DTSTART:20261022T083000\nRRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"`
  - Toutes les heures : `"RRULE:FREQ=HOURLY;INTERVAL=1"`

### 2.2 Spécifications des Actions d'Automatisation
- **`action="list"`** : Liste les automatisations existantes (`id`, `name`, `folder_id`, `rrule`, `target`, `is_active`, `next_run_at`), avec filtrage optionnel par `query` et pagination `limit=30`.
- **`action="read"`** : Inspecte la configuration intégrale (`prompt` complet, `folder_id`, `target`) des `automation_ids` avant modification.
- **`action="create"`** : Crée la tâche planifiée (`name`, `prompt`, `rrule`, `target_folder_name="Automations"`, `target_mode="new_chat"`, `target_chat_id=None`). Si `target_chat_id` (`"current"` ou UUID) est fourni sans `target_mode`, bascule automatiquement en `existing_chat`.
- **`action="update"`** : Met à jour uniquement les champs fournis (`name`, `prompt`, `rrule`, `target_folder_name`, `target_mode`, `target_chat_id`) sur l'automatisation unique ciblée par `automation_ids` :
  - Omettre `target_mode` et `target_chat_id` conserve la destination existante intacte.
  - Fournir `target_chat_id` (`"current"` ou UUID) bascule sur `existing_chat` vers cette conversation (même si `target_mode` est omis).
  - Fournir `target_mode="persistent_chat"` conserve le chat dédié existant s'il est déjà actif, ou initialise un nouveau chat dédié vierge si l'automatisation change de mode ou si l'ancien chat dédié a été supprimé.
  - Fournir `target_chat_id="reset"` (avec `target_mode="persistent_chat"` ou omis) détache explicitement le chat dédié actuel pour repartir sur une nouvelle conversation dédiée au prochain déclenchement.
- **`action="toggle"`** : Met en pause ou réactive une ou plusieurs automatisations (`is_active`) via `automation_ids` tout en recalculant la prochaine exécution (`next_run_ns`).
- **`action="delete"`** : Supprime définitivement la ou les tâches planifiées ciblées par `automation_ids`.
- **Résolution des conversations, dossiers et étiquettes** : Pour identifier un `target_chat_id` existant (ou inspecter les dossiers et étiquettes), Le Modèle DOIT utiliser `list_ui_chats`, `list_ui_folders` et `list_ui_tags` (domaine `ui_conversations`).

---

## 3. INTERACTION DIRECTE & TEMPORISATION (`ask_user_input`, `wait_timer`)
- `ask_user_input(question="", input_type="text", options=None, multi_select=False, timeout_seconds=300, questions=None)` :
  - Affiche une carte interactive de saisie dans le flux du chat principal (**ABSOLUMENT INTERDIT depuis un Sous-Agent headless ou une automatisation**). `timeout_seconds` est borné à `[10, 600]`.
  - Mode `input_type="text"` : Saisie libre pleine largeur (avec suggestions rapides si `options=["Choix A", "Choix B"]` ou `[{"label": "...", "description": "...", "recommended": true}]` est fourni). Avec `multi_select=True`, autorise la sélection multiple (cases à cocher) et retourne une `list[str]` des choix sélectionnés (incluant la saisie libre éventuelle) dans `{"status": "success", "user_input": ...}`.
  - Mode `input_type="confirm"` : Approbation binaire (`Oui` / `Non`, sans saisie libre), retournant `{"status": "success", "user_input": True}` ou `{"status": "cancelled", "user_input": False}`.
  - Mode `questions=[...]` : Questionnaire multi-étapes (1 à 5 questions structurées). Seule la clé `question` (non vide) est obligatoire ; les autres sont optionnelles : `id` (défaut `"q_1"`…`"q_5"`, suffixé `_{index}` si doublon), `header` (défaut numéroté localisé, ex. `"Question 1"`), `options` (défaut `[]`), `multi_select` (défaut `false`), `allow_other` (défaut `true`), `show_recommended` (défaut `false`). Chaque question avec `multi_select=True` retourne une `list[str]` des choix sélectionnés (plus la saisie libre éventuelle). Retourne `{"status": "success", "answers": {id: valeur}}`.
  - Annulation ou expiration du timer : retourne `{"status": "cancelled", "message": "L'utilisateur a annulé la saisie ou le délai imparti est expiré.", "user_input": null}` en modes `text` et `questions`, ou `"user_input": false` en mode `confirm`.
- `wait_timer(seconds)` :
  - Met en pause l'exécution de **`1` à `180` secondes** tout en affichant un compte à rebours en barre supérieure de l'interface. **Autorisé aux Sous-Agents** (contrairement à `ask_user_input`). **Strictement limité à 1 seul appel par boucle agentique**.

## 4. LECTURE PAGINÉE & PURGE DES SORTIES D'OUTILS DÉLESTÉES (`read_tool_output`, `delete_tool_output`)
- Lorsqu'un outil retourne `truncated: true` accompagné d'un `output_id` (sortie volumineuse délestée dans `tools_output/{output_id}.txt` avec `omitted_lines_range`), Le Modèle exploite le contenu intégral via `read_tool_output` puis nettoie via `delete_tool_output`. Si la requête de L'Utilisateur exige une restitution exhaustive ou un verbatim, il est **ABSOLUMENT INTERDIT** de synthétiser l'aperçu partiel sans paginer toutes les lignes omises.
- **Accessibilité Sous-Agent** : `read_tool_output` et `delete_tool_output` restent toujours disponibles aux Sous-Agents même lorsque `allowed_tools` est restreint.
- `read_tool_output(output_id, start_line=1, end_line=None, search_pattern=None)` :
  - Lit une fenêtre bornée (au plus **`1024` lignes** et **`64 Kio`** / `65 536` octets par appel, parcours total illimité) d'une sortie délestée identifiée par `output_id`. Les fenêtres PEUVENT être lues séquentiellement via `has_more` / `next_start_line` ou **en parallèle (jusqu'à 5 appels par tour)** lorsque `omitted_lines_range` est connu.
  - Si `search_pattern` (expression régulière) est fourni, extrait uniquement les lignes correspondantes avec `±2` lignes de contexte et les numéros de lignes exacts avant toute lecture ciblée.
- `delete_tool_output(output_id)` :
  - Supprime un fichier `tools_output/{output_id}.txt` spécifique après exploitation, ou purge l'intégralité du répertoire `tools_output/` de la session courante si `output_id="all"` ou `"*"`.

---

## 5. GESTION UNIFIÉE DES TÂCHES & CHECKLIST UI (`manage_tasks`)
- **Signature unifiée (`manage_tasks(action="set"|"update"|"add"|"remove"|"read"|"clear", tasks=None, updates=None, task_ids=None, plan_id=None)`)** :
  - Réservée au Modèle principal et aux automatisations CRON (**ABSOLUMENT INTERDITE aux Sous-Agents headless** -> `headless_forbidden`).
  - **6 actions** :
    - `set` : initialise ou remplace la checklist (`tasks=[{"content": "...", "status": "pending", "id": "1"}, {"content": "...", "id": "1.1"}, {"content": "...", "id": "1.1.1"}]` ; le parent et l'indentation sont déduits automatiquement de `id`, ou auto-générés à la racine si `id` est omis). Protégé sur un plan `'executing'` (`active_plan_protected`).
    - `update` : mise à jour par lot (`updates=[{"id": "1.1", "status": "completed", "content": "..."}]`) avec **rollup automatique** des tâches parentes conteneurs et **cascade descendante** des statuts terminaux.
    - `add` : ajoute des tâches à la racine (si `id` omis) ou sous un parent déduit de `id` (ex: passer `id="1.2.3"` pour insérer sous `"1.2"`, avec auto-incrément anti-collision ; retourne `error_code="task_not_found"` si le parent déduit est introuvable).
    - `remove` : supprime les tâches ciblées par `task_ids` et leurs descendants (interdit sur plan `'executing'` -> utiliser `status="cancelled"`).
    - `read` : restitue l'arbre complet et le récapitulatif d'avancement des feuilles.
    - `clear` : efface la checklist `standalone` et la barre UI (refusé sur un plan actif -> utiliser `manage_plan(action="close")`).
  - **5 statuts canoniques** : `pending`, `in_progress`, `completed`, `failed`, `cancelled`.
  - **Mode `standalone` vs Plan (`executing`/`proposed`)** :
    - Lorsque `plan_id` est omis, `manage_tasks` cible automatiquement le plan `'executing'` actif s'il existe, sinon bascule en checklist `standalone` (persistée en session et projetée en barre de tâches UI ; purgée automatiquement dès que toutes les feuilles deviennent terminales `completed`/`cancelled`).
    - Lorsque `plan_id` est fourni, cible explicitement le plan (`proposed` modifiable hors projection UI, ou `executing` synchronisé avec la barre UI ; refusé si le plan est clôturé `plan_already_closed`).

## 6. ACTIVATION DYNAMIQUE DE PACKS D'OUTILS (`activate_tool_packs`)
- **Signature (`activate_tool_packs(pack_ids)`)** : Active un ou plusieurs packs d'outils spécialisés à la demande pour la session courante.
- **Sémantique append-only & KV-Cache** : Les nouveaux packs sont ajoutés en fin de liste persistée (`active_tool_packs`) sans modifier ni invalider le préfixe initial des outils déjà exposés au LLM ; les outils débloqués deviennent appelables dès le tour suivant, et la réponse retourne leur liste avec la première ligne de description.
- **Cycle de vie & compaction** : Lors d'une compaction contextuelle, les packs dont aucun outil (ni appel à `activate_tool_packs`) ne subsiste dans les tours récents conservés sont automatiquement purgés afin de réallouer la fenêtre de contexte.
