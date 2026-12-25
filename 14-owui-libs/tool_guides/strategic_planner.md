---
domain_id: strategic_planner
version: 6.49.4.1
updated_at: 2026-12-18
name: Planification Stratégique & Suivi Tactique
description: Conception de plans d'action (MODEL_PROMETHEUS), audit contradictoire et amorçage par validation utilisateur adossés au workspace plans du Codex, avec pointage déterministe des tâches via manage_tasks (0 appel LLM, batch natif, rollup et projection UI).
tools: [consult_plan, manage_plan]
keywords: [plan, planning, planification, strategy, stratégie, tasks, tâches, checklist, roadmap, plans, max_tokens]
---

# MANUEL OPÉRATIONNEL : PLANIFICATION STRATÉGIQUE (`strategic_planner`)

## 1. ARBITRAGE, MACHINE À ÉTATS & CYCLE DE VIE DU PLAN
- **Arbitrage `/plan` vs `manage_plan(action="build")` vs `manage_tasks`** :
  - **Commande `/plan`** : Interdit tout outil modificateur (y compris `manage_plan`) — Le Modèle DOIT rédiger le plan formel directement dans sa réponse et attendre la validation de L'Utilisateur.
  - **`manage_plan(action="build")` (`strategic_planner`)** : Chantier complexe multi-étapes nécessitant un suivi tactique durable et versionné dans le Codex (`plans`).
  - **`manage_tasks`** : Outil déterministe unifié (0 appel LLM, batch natif, rollup parent automatique) gérant à la fois le pointage d'un plan (`executing` ou `proposed`) et les checklists légères en mode `standalone` dans la barre de tâches UI.
- **Guidage UI & Accès Sous-Agents** : L'Utilisateur peut consulter l'historique des révisions ou supprimer un plan hors exécution dans **`Codex & Fichiers → Plans [LECTURE SEULE]`**, et régler la profondeur des sous-tâches (`1..5`, défaut `3`) via **`+` → `Outils` → icône `Vannes`** d'**`ECHO - Planificateur stratégique`** (cliquer sur **`Par défaut`** → **`Sur mesure`** → **`Enregistrer`**). Les Sous-Agents sont strictement restreints à `consult_plan` (`action="read"` | `"analyze"`) (`manage_plan` et `manage_tasks` sont interdits en sous-agent).

Le Planificateur Stratégique génère, versionne sous Git et maintient deux fichiers couplés dans le workspace dédié `plans` du Codex (indexés dans le Registre Unifié sous `resource_type="plan"`) :
1. **Fichier de Stratégie** : `{plan_id}_{slug}.md` (Objectif, architecture, phases).
2. **Fichier des Tâches** : `tasks_{plan_id}_{slug}.md` (Checklist tactique normalisée en arbre hiérarchique avec IDs canoniques).

Modèles, profondeurs et timeouts :
- `manage_plan(action="build")` et `consult_plan(action="analyze")` s'exécutent sous `MODEL_PROMETHEUS` (effort `high`), `manage_plan(action="update")` s'exécute sous `MODEL_APOLLO` (effort nominal `high`), et le pointage des tâches via `manage_tasks` est 100 % déterministe (0 appel LLM).
- Timeout par appel LLM : **`180s`**. Profondeur hiérarchique maximale par défaut : **`3`**.

### Séquence Opérationnelle Impérative
1. **Création (`proposed`)** :
   - Le Modèle DOIT appeler `manage_plan(action="build", goal=..., context=...)`.
   - Le plan est créé au statut `'proposed'`. Le Modèle **DOIT** présenter la stratégie à L'Utilisateur et attendre sa validation avant toute exécution.
2. **Audit Contradictoire & Révision Stratégique** :
   - `consult_plan(action="analyze", plan_id=..., focus="Applicabilité, logique, dépendances et bonnes pratiques", context_info="")` : Délègue un audit critique non modificateur pour vérifier la cohérence, les dépendances et les angles morts du plan (opérable sur tout statut existant).
   - `manage_plan(action="update", plan_id=..., instructions=...)` : Modifie la stratégie d'un plan (**statut `'proposed'` uniquement**).
3. **Amorçage Officiel de l'Exécution (`proposed ➔ executing`)** :
   - Dès que L'Utilisateur demande de lancer le plan, Le Modèle **DOIT IMPÉRATIVEMENT** invoquer `manage_plan(action="process", plan_id=..., user_already_validated=False)` **AVANT** d'exécuter la première tâche.
   - En session interactive, si `user_already_validated=False` (défaut), une modale interactive demande confirmation à L'Utilisateur ; si L'Utilisateur a déjà explicitement validé dans son message, Le Modèle DOIT passer `user_already_validated=True`. En contexte headless (Sous-Agent) ou automatisation planifiée, `manage_plan(action="process")` court-circuite la modale interactive et passe automatiquement le plan au statut `'executing'` même lorsque `user_already_validated=False`.
   - `manage_plan(action="process")` bascule le statut du plan à `'executing'`, verrouille `manage_plan(action="update")`, normalise le fichier de tâches, purge une éventuelle checklist `standalone` antérieure et projette les tâches dans la barre UI.
4. **Exécution Séquentielle & Pointage Tactique (`executing`)** :
   - Le Modèle DOIT exécuter les tâches dans l'ordre chronologique.
   - Après **CHAQUE** tâche accomplie ou échouée, Le Modèle DOIT appeler `manage_tasks(action="update", updates=[{"id": "...", "status": "..."}])` pour mettre à jour de façon déterministe `tasks_{plan_id}_{slug}.md` et la barre UI (batch natif, rollup parent automatique, 0 appel LLM).
5. **Clôture Officielle (`executing` ➔ `success|partial|failed|abandoned` ou `proposed` ➔ `abandoned`)** :
   - Une fois l'exécution terminée (ou pour abandonner un plan), Le Modèle **DOIT IMPÉRATIVEMENT** appeler `manage_plan(action="close", plan_id=..., final_status=..., execution_summary=...)` pour basculer le statut du plan vers le statut terminal adapté (`success`, `partial`, `failed`, `abandoned`), purger la projection UI associée si active et consigner la section `## Synthèse d'exécution`.

---

## 2. SPÉCIFICATIONS DES PARAMÈTRES & CODIFICATION DES TÂCHES

### 2.1 `manage_plan(action="build", goal, context)`
- `goal` : Objectif final mesurable de la mission.
- `context` : Contraintes techniques, périmètre, ressources existantes et décisions préalables.
- **Retour** : Génère `plan_id` et retourne la stratégie complète ainsi que les tâches initiales.

### 2.2 `consult_plan(action="analyze")` & `manage_plan(action="update")`
- `consult_plan(action="analyze", plan_id, focus="Applicabilité, logique, dépendances et bonnes pratiques", context_info="")` : Restitue un rapport d'audit critique sans altérer les fichiers du plan.
- `manage_plan(action="update", plan_id, instructions)` : Réécrit la stratégie et les tâches d'un plan au statut `'proposed'` selon `instructions`.

### 2.3 `manage_plan(action="process", plan_id, user_already_validated=False)`
- Fait transiter un plan `'proposed'` vers `'executing'` (modale de confirmation en interactif si `user_already_validated=False`, avec délai SSOT de **`300s`** borné à `10..600s` et retour `error_code="user_refused"` en cas de refus ou d'expiration ; transition directe automatique en contexte headless/automatisation).

### 2.4 Pointage Tactique Déterministe via `manage_tasks` (domaine `ui_calendar_and_automations`)
Outil exclusif pour consulter ou mettre à jour les tâches de `tasks_{plan_id}_{slug}.md` sans altérer la stratégie globale ni consommer d'appel LLM :
- **Résolution automatique** : lorsque `plan_id` est omis, `manage_tasks` cible automatiquement le plan `'executing'` actif (projection UI temps réel active) ; un `plan_id` explicite permet également d'ajuster les tâches d'un plan `'proposed'` avant amorçage.
- **Actions autorisées en plan `'executing'`** : `update` (lot `updates=[{"id": "1.1", "status": "completed"}, ...]` avec rollup automatique des conteneurs et cascade descendante terminale), `add` (la hiérarchie est déduite exclusivement depuis `id`, ex. `id="1.2.3"` pour insérer sous `"1.2"`, ou `id` omis pour ajouter à la racine) et `read`. Les actions `set`, `remove` et `clear` sont protégées/interdites sur un plan `'executing'` (`status='cancelled'` à privilégier sur `update`).
- **Codification des Statuts & Marqueurs Markdown** :
  - `pending` (`[ ]`) : Tâche en attente (Non commencée).
  - `in_progress` (`[/]`) : Tâche en cours d'exécution.
  - `completed` (`[x]`) : Tâche terminée avec succès.
  - `failed` (`[!]`) : Tâche échouée ou bloquée.
  - `cancelled` (`[-]`) : Tâche ignorée ou obsolète.

### 2.5 `manage_plan(action="close", plan_id, final_status, execution_summary)`
Outil exclusif de clôture formelle d'un plan (`plan_id`), qui purge automatiquement la barre UI liée au plan.
- `final_status` : Statut terminal obligatoire parmi `success`, `partial`, `failed`, `abandoned`. Un plan au statut `'proposed'` DOIT être clôturé exclusivement avec `final_status='abandoned'`.
- `execution_summary` : Synthèse non vide des actions menées et résultats obtenus, consignée sous `## Synthèse d'exécution`.

### 2.6 `consult_plan(action="read", plan_id)` & `manage_plan(action="delete", plan_id)`
- `consult_plan(action="read", plan_id)` : Restitue simultanément le contenu intégral du fichier de stratégie et du fichier de tâches.
- `manage_plan(action="delete", plan_id)` : Supprime définitivement un plan hors exécution du Codex et nettoie son entrée dans le Registre Unifié (refusé avec `error_code="action_forbidden"` si le plan est au statut `'executing'`, imposant `manage_plan(action="close")` au préalable).

---

## 3. GARDE-FOUS & INTERDICTIONS FORMELLES
- **Gatekeeper 1 (Verrou Stratégique)** : `manage_plan(action="update")` refuse toute modification dès que le statut du plan n'est plus `'proposed'` (en cours d'exécution, utiliser `manage_tasks` et `manage_plan(action="close")`).
- **Gatekeeper 2 (Interdiction de Bypass)** : Il est **ABSOLUMENT INTERDIT** d'utiliser `manage_plan(action="update")` ou `edit_codex` pour modifier manuellement `status:` dans le frontmatter YAML. Seul `manage_plan(action="process")` est habilité à passer un plan à `'executing'`, et seul `manage_plan(action="close")` est habilité à le clôturer vers un statut terminal.
- **Blocage `action="delete"` sur plan actif** : `manage_plan(action="delete")` interdit toute suppression d'un plan au statut `'executing'` (`error_code="action_forbidden"`) tant qu'il n'a pas été clôturé via `manage_plan(action="close")`.
- **Rejet sur Troncature (`output_truncated_max_tokens`)** : Sur `manage_plan(action="build")` et `manage_plan(action="update")`, toute réponse modèle tronquée (`finishReason="MAX_TOKENS"`) est rejetée avec `error_code="output_truncated_max_tokens"` sans modifier les fichiers du plan.
- **Verrouillage Post-Clôture** : Une fois le plan clôturé (`success`, `partial`, `failed`, `abandoned`), toute modification via `manage_plan(action="update")`, `manage_tasks` ou nouvelle clôture via `manage_plan(action="close")` est **ABSOLUMENT INTERDITE**.
- **Restriction Sous-Agents** : Dans un Sous-Agent, seul `consult_plan` (`read`, `analyze`) est accessible ; `manage_plan` et `manage_tasks` sont bloqués (`DELEGATE_AGENT_BLACKLIST` / `headless_forbidden`).
- **Codes d'erreur déterministes (`error_code`)** : `plan_not_found` (identifiant de plan introuvable), `invalid_status` (état incompatible avec l'opération), `plan_already_closed` (modification ou clôture sur un plan déjà terminal), `action_forbidden` (action interdite sur cet état, ex: `manage_plan(action="delete")` sur `'executing'`), `active_plan_protected` (`set`/`clear` interdit sur plan actif via `manage_tasks`), `empty_summary` (`execution_summary` vide à la clôture), `output_truncated_max_tokens` (sortie modèle tronquée) et `user_refused` (refus ou expiration de la modale de confirmation `manage_plan(action="process")`).
- **Hygiène Anti-Accumulation des Plans** : Lorsque L'Utilisateur demande des ajustements sur un plan au statut `'proposed'`, Le Modèle **DOIT** réviser le plan existant via `manage_plan(action="update")` plutôt que de créer un nouveau plan redondant via `manage_plan(action="build")`. Lorsqu'un plan au statut `'proposed'` ou `'abandoned'` devient caduc, Le Modèle **DOIT** le purger via `manage_plan(action="delete", plan_id=...)` afin d'éviter toute accumulation d'artefacts obsolètes dans le workspace `plans`.
