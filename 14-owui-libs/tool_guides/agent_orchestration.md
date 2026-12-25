---
domain_id: agent_orchestration
version: 6.68.2.1
updated_at: 2026-12-25
name: Orchestration Multi-Agents, Sous-Agents Autonomes, Data Broker & Skills
description: Délégation par tranches supervisées (delegate_to_agent), pilotage unifié (control_subagents), Table Ronde Delphi (consult_council), Phalange Multi-Niveaux (consult_phalanx), Data Broker, gestion des Skills et routage cognitif.
tools: [delegate_to_agent, control_subagents, consult_council, consult_phalanx, manage_skills, ask_data_broker]
keywords: [agent, sous-agent, subagent, delegation, slice, tranche, checkpoint, council, roundtable, table_ronde, delphi, phalanx, phalange, cohort_id, cohorte, allowed_tools, stratege, strategist, capitaine, captain, hoplite, handoff, skill, data_broker, sub_sid, parallele, parallel, steer, resume, suspend, kill, summarize, cascade, repli, fallback, clamping, block_reason, filter, filtre, model_zephyr, model_apollo, model_prometheus, model_athena, target_model_key, adapt_cognition, thinking_level, xhigh, thinking_policy, cognitive_routing]
quickstarts:
  consult_council: consult_council(question='...', participants=['skill_1','skill_2'], council_id='...') — conseil Delphi multi-tours.
  consult_phalanx: consult_phalanx(objective='...', strategist_model='MODEL_PROMETHEUS:medium') — mission hiérarchique multi-fronts.
  ask_data_broker: ask_data_broker(query='...', allowed_tools=...) — collecte multi-sources MCP/Web.
---

# MANUEL OPÉRATIONNEL : ORCHESTRATION MULTI-AGENTS & SKILLS (`agent_orchestration`)

## 1. MATRICE D'ARBITRAGE DES 4 MOTEURS DE DÉLÉGATION

| Moteur | Architecture & Modèles | Cas d'Usage Nominal | Gestion des Sessions |
| :--- | :--- | :--- | :--- |
| **`delegate_to_agent`** | 1 Sous-Agent autonome outillé (défaut `MODEL_APOLLO`, exécuté par **tranches coopératives de 8 tours d'outils (jusqu'à 5 appels parallèles/tour) / 120s** sans limite préalable de mission, avec disjoncteur PARE à 3 erreurs). Parallélisable (jusqu'à 4 Sous-Agents simultanés par tour). | Tâche spécialisée isolée, exécution technique multi-outils, offload cognitif parallèle. | `sub_sid` piloté via **`control_subagents`**. |
| **`consult_council`** | **Table Ronde Delphi** (réservée exclusivement à l'Orchestrateur principal) : 1 à 7 profils (`participants` = liste de `skill_id`) démultipliés par `multiplier` ($1 \dots 5$, min 2 participants effectifs) débattant en parallèle sur $R$ tours ($3 \dots 10$, **3 tours d'outils par défaut (`0..6` via Vanne) / 120s par round Delphi**, défaut `MODEL_PROMETHEUS:medium`) + Synthétiseur (`MODEL_PROMETHEUS`, synthèse `high`). | Sujet multidimensionnel, incertain ou stratégique nécessitant un débat contradictoire multi-perspectives ou intra-spécialité. | `council_id` piloté via **`control_subagents`**. |
| **`consult_phalanx`** | **Phalange Multi-Niveaux** (réservée exclusivement à l'Orchestrateur principal, profondeur max : 3 niveaux `Stratège` → `Capitaine` → `Hoplite`) : `Stratège` (défaut `MODEL_PROMETHEUS:medium`, **15 tours / 300s**) → `Capitaine` optionnel (**15 tours / 300s**) → `Hoplite` (défaut `MODEL_APOLLO:medium`, **8 tours / 120s**), coopération latérale (`status`, `collect`, `steer`), relais `handoff` (`acquis`, `ressources`, `mission`, plafond `4` relais), isolation paresseuse `sandbox/<sub_sid>/`, espace collaboratif étanche `sandbox/<group_id>/` (`notes/<sub_sid>.md`, `shared/`) et lecture RAG locale partagée intra-`phx_*` (suppression isolée par `sub_sid`). | Livrables complexes multi-fronts (code critique, architecture, rédaction formelle multi-parties) exigeant une orchestration hiérarchique, des relais contrôlés et une vérification itérative (**coût tokens élevé : accord préalable requis**). | `phalanx_id` (`phx_<id>`) piloté via **`control_subagents`** (`filter_type="phalanx"`). |
| **`ask_data_broker`** | Sous-Agent `MODEL_APOLLO` (`high` nominal) pré-câblé sur recherche Web, Identity Vault, MCP et `upload_file_to_drive`, exécuté par **tranches coopératives de 8 tours d'outils / 120s** (`thread_databroker_<hex8>`). | Collecte, extraction et transfert vers le Cloud de données externes structurées (Web + MCP) sans saturer Le Modèle principal. | `thread_databroker_<hex8>` persisté, pilotable via **`control_subagents`** (`filter_type="agent"`). |

### 1.1 Routage Cognitif, Effort de Réflexion (`MODEL_*:level`) & Repli Automatique
- **Niveaux supportés par modèle** : `MODEL_ZEPHYR` (`minimal`, `low`, `medium`, `high` ; défaut `high`), `MODEL_APOLLO` (`low`, `medium`, `high`, `xhigh` ; défaut `high`), `MODEL_PROMETHEUS` (`low`, `medium`, `high`, `xhigh` ; défaut `medium`), `MODEL_ATHENA` (`low`, `medium`, `high` ; défaut `medium` — `xhigh` non supporté sur `MODEL_ATHENA`, soit 15 combinaisons `MODEL_*:level` résolues selon les capacités du moteur conversationnel actif).
- **Coût cumulatif** : Les *thinking tokens* sont facturés au tarif output et consommés **à chaque tour d'outil** d'une tranche (8 à 15 tours). De plus, sur des boucles multi-tours, la **relecture du préfixe de contexte (cache)** domine souvent le volume total de tokens, ce qui justifie de réutiliser un Sous-Agent déjà chaud (`resume`) plutôt que de multiplier les créations à froid et de borner le nombre de tours. Adapter systématiquement l'effort via la notation `MODEL_*:level` selon le profil de tâche :

| Couple `Modèle:thinking_level` | Profil de Tâche Recommandé |
| :--- | :--- |
| **`MODEL_ZEPHYR:minimal`** / **`MODEL_ZEPHYR:low`** | Tri, extraction, sondage rapide, formatage déterministe. |
| **`MODEL_APOLLO:low`** | Sondage de codebase/fichiers, lecture analytique simple, collecte structurée. |
| **`MODEL_APOLLO:medium`** / **`MODEL_PROMETHEUS:medium`** | Exécution algorithmique, code cadré, exécution et diagnostic de tests. |
| **`MODEL_APOLLO:high`** | Définition algorithmique, analyse complexe, débogage ciblé non trivial. |
| **`MODEL_PROMETHEUS:high`** / **`MODEL_ATHENA:medium`** → **`:high`** | Architecture complexe, délibération de Conseil critique, débogage systémique multi-composants. |
| **`:xhigh`** (`APOLLO` / `PROMETHEUS`) | Effort ultime sur point dur critique sans escalader de moteur (à faible nombre de tours). |

- **Spécificités des outils spécialisés** : `ask_data_broker` passe en `high` nominal par défaut et `delegate_to_n8n_grapher` reste en `medium` nominal, tandis que `delegate_web_browsing` (`low` en navigation, `high` en inspection/synthèse) et `delegate_desktop_agent` (`medium` en action, `high` en inspection/synthèse) restent en modèle pur géré dynamiquement tour par tour.
- Tout modèle demandé pour un Sous-Agent, Conseil ou Phalange (`target_model_key`, `strategist_model`, `worker_model`, `target_model`, `synthesis_model`) est plafonné par les **Vannes** de L'Utilisateur en mode `AUTO`, et remplacé par le palier configuré en mode `MANUAL`.
- La Vanne **`Thinking Policy`** de l'Orchestrateur principal ne s'applique pas aux Sous-Agents (ceux-ci utilisent explicitement le suffixe `:level` fourni ou, à défaut, le niveau nominal du modèle).
- **Effort de réflexion de l'Orchestrateur principal (`Thinking Policy` & `adapt_cognition`)** :
  - `Thinking Policy` gouverne exclusivement l'Orchestrateur principal (jamais les Sous-Agents) : **`AUTO`** (défaut : démarre au niveau nominal et autorise un Boost Thinking ponctuel sur le tour courant), **`DEFAULT`** (nominal fixe), **`CUT`** (`-1` cran fixe), **`BOOST`** (`+1` cran fixe) ou **`MAX`** (maximum supporté fixe). Le paramètre `thinking` sur `adapt_cognition` n'est exposé **que lorsque `Thinking Policy = AUTO`**, et disparaît dès que `Thinking Policy` vaut `DEFAULT`, `CUT`, `BOOST` ou `MAX` (qui imposent un niveau fixe à chaque tour).
  - En politique **`AUTO`**, `adapt_cognition` expose `thinking` (`"default"` | `"boost"`, `+1` cran sur le tour courant : `high → xhigh` sur `MODEL_APOLLO`, `medium → high` sur `MODEL_PROMETHEUS` / `MODEL_ATHENA`) lorsque le moteur actif est boostable (actif également si `COGNITIVE_MODE="MANUAL"`, tant que `Thinking Policy = AUTO` et que le moteur actif dispose d'un cran supérieur), et reste maintenu dans le schéma sur tout le tour pour préserver le cache. Depuis `MODEL_ZEPHYR` (déjà à son effort maximal `high`), `thinking="boost"` reste exposé en mode `AUTO` uniquement pour accompagner une escalade vers un `target_model` boostable (avec `target_model` requis). Ce Boost Thinking est **strictement borné au tour Utilisateur courant** (persiste sur les sous-tours d'outils du même tour puis revient automatiquement au nominal au tour suivant — ne jamais rappeler l'outil pour redescendre).
  - **Règle d'arbitrage Boost intra-modèle vs Escalade de modèle** :
    - **Orchestrateur sous `MODEL_ZEPHYR`** : en mode `AUTO`, seuls les **6 outils réflexes** sont autorisés (`search_sessions_context`, `search_meta_artifacts`, `search_web`, `search_instant_answer`, `tool_advisor`, `adapt_cognition`) ; tout autre outil déclenche le blocage `cognitive_escalation_required`. Si `adapt_cognition` est disponible, escalader (`target_model >= MODEL_APOLLO`, en `thinking="default"` ou `"boost"`) avant tout autre outil hors réflexe ou dès sortie du régime réflexe.
    - **Filtrage capacitaire multi-moteurs** : `adapt_cognition` refuse un palier non configuré (`model_unavailable`) ou à fenêtre trop petite pour la charge courante (`model_unavailable_capacity`) ; en cascade, les paliers indisponibles ou à fenêtre insuffisante sont sautés automatiquement, tandis qu'une erreur fatale HTTP 400 stoppe sans repli.
    - **Boost intra-modèle** (`thinking="boost"` sans `target_model`) : à utiliser lorsque le moteur actif suffit structurellement mais exige une réflexion plus dense ou plus large sur le tour courant (`MODEL_APOLLO` `high → xhigh`, `MODEL_PROMETHEUS` / `MODEL_ATHENA` `medium → high`), en préservant le Prompt Cache sans changement de moteur.
    - **Escalade de modèle** (`target_model` supérieur, en `thinking="default"` ou combiné à `thinking="boost"`, y compris depuis `MODEL_ZEPHYR`) : à privilégier lorsque la complexité relève structurellement du palier supérieur (architecture multi-composants / orchestration → `MODEL_PROMETHEUS` ; raisonnement formel / audit critique → `MODEL_ATHENA`).
- En cas d'erreur technique API (quota/429, 503, timeout) ou de blocage par filtre d'inférence (`block_reason`), les Sous-Agents disposent d'un **repli automatique permanent** vers le palier inférieur jusqu'à `MODEL_ZEPHYR` (non désactivable, même en mode `MANUAL`).

### 1.2 Guidage UI pour L'Utilisateur
- **Gérer les compétences** : **`Espace de travail → Skills`** (créer, modifier ou supprimer ses Skills).
- **Superviser les Sous-Agents en direct** : indicateur **`Sous-agents`** en barre supérieure ou onglet **`Sous-Agents & Outils`** (suivi live, injection directe de consignes, pause/reprise/arrêt/fermeture avec archive 24 h).
- **Régler le budget d'outils par round d'un Conseil** : menu **`+` → `Outils` → icône `Vannes`** d'**`ECHO - Orchestration de conseil`**, cliquer sur **`Par défaut`** pour basculer en **`Sur mesure`** (plage `0..6`, défaut `3`), puis **`Enregistrer`**.

---

## 2. GOUVERNANCE DES COMPÉTENCES (`SKILLS` — `manage_skills`)
Les **Skills** définissent l'expertise métier et la méthodologie d'un Sous-Agent (REQUIS pour chaque participant de `consult_council` ; optionnel pour `delegate_to_agent` et les membres d'une Phalange `consult_phalanx`).
- **Séquence Impérative avant Délégation** :
  1. Le Modèle DOIT appeler `manage_skills(action="search", need_description="...")` (top 3 des `skill_id` par pertinence sémantique) ou `manage_skills(action="list")` (catalogue complet).
  2. Pour inspecter les directives d'un Skill existant (ou avant toute mise à jour afin de ne rien écraser involontairement) : `manage_skills(action="read", skill_id="...")`.
  3. **Création ou mise à jour (`action="forge"`)** : Si aucune expertise existante ne couvre le besoin (ou si un Skill doit être enrichi), Le Modèle DOIT appeler `manage_skills(action="forge", skill_id=..., name=..., description=..., instructions=..., require_web_grounding=False)` :
     - `skill_id` : Identifiant en `snake_case` (ex: `"expert_sec_cloud"`). Un `skill_id` déjà existant est intégralement remplacé.
     - `name` & `description` : Chacun sur **une seule ligne** ; `description` doit cibler clairement le domaine et les cas d'usage pour rester détectable par `manage_skills(action="search")`.
     - `instructions` : Prompt système complet rédigé selon le protocole **PCI** (impersonnel, formalisme libre univoque à haut ratio signal/bruit, déterminisme modal), **sans en-tête YAML (`---`)**.
     - `require_web_grounding=True` : Oblige Le Sous-Agent à vérifier l'état de l'art récent sur le Web avant toute réponse ou action.
     - **Non-duplication** : Les `instructions` NE DOIVENT PAS recopier les principes généraux du Kernel ni les contrats de `tool_advisor` ; elles se concentrent strictement sur la procédure métier propre au Skill.
     - **Critère de validation intégré** : Tout Skill procédural DOIT inclure une étape de vérification finale explicite (quoi contrôler pour confirmer la réussite : sortie, schéma, relecture).
- `manage_skills(action="delete", skill_id="...", timeout_seconds=300)` : Supprime un Skill de L'Utilisateur après confirmation via modale interactive (`timeout_seconds` borné dans `[10, 600]`, défaut `300s` ; **ABSOLUMENT INTERDIT depuis un Sous-Agent headless ET en automatisation planifiée**).

---

## 3. SPÉCIFICATIONS DES MOTEURS D'AGENTS & GESTION DES SESSIONS

### 3.1 Agent Autonome par Tranches Supervisées (`delegate_to_agent`) & Parallélisme
- Signature : `delegate_to_agent(task, system_prompt=None, skill_id=None, sub_sid=None, with_context_distillate=False, target_model_key=None, allowed_tools=None, can_delegate=False, cohort_id=None)`.
- `task` : Mission détaillée (protocole PCI) ou directive de reprise/clarification.
- `skill_id` & `system_prompt` : Si les deux sont fournis, ils se combinent (`skill_content + system_prompt`). Si les deux sont omis, Le Sous-Agent hérite du noyau cognitif de base.
- `sub_sid` : Identifiant (`^[a-zA-Z0-9_-]{3,96}$`) choisi par Le Modèle principal (ex: `"audit_api"`, `"test_db"`) ou auto-généré si omis. **Pour lancer plusieurs Sous-Agents en parallèle dans le même tour**, Le Modèle DOIT émettre plusieurs appels `delegate_to_agent` simultanés avec des `sub_sid` explicites distincts.
- `with_context_distillate: bool = False` : Lorsque `True` (actif **uniquement sans `sub_sid`**, lors d'une création initiale), injecte un résumé distillé de la conversation principale dans le prompt initial du Sous-Agent.
- `target_model_key` (optionnel) : Couple `MODEL_*:level` parmi les 15 combinaisons (`MODEL_ZEPHYR:{minimal,low,medium,high}`, `MODEL_APOLLO|MODEL_PROMETHEUS:{low,medium,high,xhigh}` et `MODEL_ATHENA:{low,medium,high}` ; défaut `MODEL_APOLLO`, soit `high` nominal). Consulter la matrice §1.1 pour choisir l'effort adapté.
- `can_delegate` (`bool`, défaut `False`) : Autorise Le Sous-Agent à mandater à son tour des Sous-Agents subordonnés (et les spécialistes hiérarchiques `ask_data_broker`, `delegate_to_n8n_grapher`, `delegate_deep_research`, `delegate_web_browsing`, `delegate_desktop_agent`) tant que la profondeur reste `< 3` (profondeur max : 3 niveaux `Stratège` → `Capitaine` → `Hoplite`).
- `cohort_id` (`Optional[str]`, défaut `None`) : Identifiant passé **sans préfixe `phx_`** qui rattache Le Sous-Agent à une **Cohorte légère** pilotée directement sous Le Modèle principal sans déployer de `Stratège` intermédiaire via `consult_phalanx`. Normalisé par `sanitize_echo_id` (caractères non alphanumériques hors `-_` retirés (ASCII `[a-zA-Z0-9_-]` recommandé), repli `"cohort"`) puis **`_` convertis en `-`** avant préfixage en `group_id="phx_<id>"` (un préfixe `phx_` fourni à tort deviendrait `phx_phx-...`). Utiliser ce `group_id` normalisé (tirets) pour l'espace collaboratif `sandbox/phx_<id>/`. Active la coopération latérale entre pairs de la cohorte (`status`, `collect`, `steer`, `handoff`) via `control_subagents`.
- `allowed_tools` (`Optional[List[str]]`, défaut `None`) : Restreint explicitement les outils métier du Sous-Agent. Les outils système (`tool_advisor`, `read_tool_output`, `delete_tool_output`) ainsi que `adapt_cognition` restent toujours accessibles, tandis que les outils UI, récursifs et de mémoire long-terme demeurent ABSOLUMENT INTERDITS (sauf déblocage des spécialistes hiérarchiques lorsque `can_delegate=True`).
- **Gouvernance par Tranches Coopératives & 3 Statuts Non Terminaux à Reprendre** :
  - Chaque invocation ou reprise accorde une tranche fraîche de **8 tours d'outils** (jusqu'à 5 appels parallèles par tour) ou **120 secondes** (ou **15 tours / 300s** si `can_delegate=True`).
  - Lorsqu'un Sous-Agent s'interrompt sans terminer sa mission, Le Modèle DOIT analyser son statut et reprendre via `control_subagents(action="resume", target_ids=[...], directive="...")` :
    1. **`suspended_checkpoint`** : Fin de tranche atteinte avec synthèse d'étape (reprendre avec directive d'orientation ou de poursuite).
    2. **`suspended_pare_alert`** : Disjoncteur PARE déclenché après 3 erreurs d'outils consécutives (reprendre avec correctif explicite ou changer de stratégie).
    3. **`pending_question`** : Arbitrage bloquant émis avec `QUESTION: <question précise>` (relayer d'abord la question à L'Utilisateur, puis reprendre en injectant sa réponse dans `directive`).
- **Règles de Coordination, Dimensionnement & Brief** :
  - **Brief auto-suffisant** : Tout Sous-Agent démarre à froid (hors `with_context_distillate=True`). La consigne `task` DOIT expliciter : *(1)* le périmètre possédé, *(2)* le périmètre interdit, *(3)* les chemins/faits non triviaux, *(4)* le critère de fin et les vérifications/tests à exécuter, et **ne mentionner que les outils réellement accessibles** selon `allowed_tools` et le grade.
  - **Anti-sur-parallélisation & anti-double-lecture** : Ne paralléliser que des volets strictement disjoints (1 fichier/cible/question = 1 unité) ; proscrire une vague préalable de lecture seule lorsque les auteurs peuvent lire eux-mêmes (ne scouter en amont que pour décider le découpage) ; ne pas déléguer des micro-modifications séquentielles fortement couplées.
  - **Séparation Auteur / Vérificateur** : Lorsqu'un Sous-Agent est dédié à la vérification, il **NE DOIT JAMAIS** éditer les fichiers produit (il renvoie les défauts au propriétaire), il teste aussi les appelants et frontières inter-modules (pas uniquement la liste de tests fournie par l'auteur) et supprime ses scripts de vérification temporaires.
  - **Zéro copier-coller massif** : Dans les consignes et Cohortes légères (`cohort_id`), transmettre des pointeurs exacts (URNs `codex:`, `sandbox/<sub_sid>/...`, `sandbox/<group_id>/notes/<sub_sid>.md`, IDs, plages de lignes) plutôt que recopier des rapports bruts.

### 3.2 Contrôleur Unifié des Sous-Agents (`control_subagents`)
Signature : `control_subagents(action="status", target_ids=None, filter_type="all", directive=None, target_model_key=None, allowed_tools=None, handoff=None)`.
Outil unique gouvernant le cycle de vie de tous les Sous-Agents unitaires (`sub_sid`), conseils (`council_id`), Phalanges (`phx_<id>`) et sessions navigateur (`thread_web_*`), ainsi que la coopération latérale entre pairs d'une même Phalange ou Cohorte :
- **Droits d'un `Hoplite` (`can_delegate=False`)** : Un `Hoplite` est strictement limité aux actions latérales `status | collect | steer | handoff`, sans possibilité de modifier `target_model_key` ni `allowed_tools`.
- `allowed_tools` (`Optional[List[str]]`, défaut `None`, **réservé à l'Orchestrateur principal et aux supérieurs `can_delegate=True`** — refusé à tout `Hoplite` `can_delegate=False`) : Modifie dynamiquement en vol (ou lors d'un `steer`, `resume` ou `handoff`) les outils autorisés sur les cibles :
  - `["*"]` : Lève la restriction personnalisée (`allowed_tools=None`, accès à tout le pool autorisé).
  - `[]` ou `["none"]` : Restreint aux seuls outils système (`tool_advisor`, `read_tool_output`, `delete_tool_output`) et `adapt_cognition`.
  - `["+outil", "-outil"]` : Patch incrémental ajoutant ou retirant des outils de la liste courante.
  - `["outil_a", "outil_b"]` : Remplacement complet par la liste explicite fournie.
- `action` :
  - `"status"` (défaut) : État temps réel des sessions (`status`, affichage `Tours d'outils : X/Y` — ou `Mode : Synthèse statique` sur une synthèse de Conseil ou une session de génération d'image —, tranche `slice_turns_used/limit`, cumul `total_turns_used`, `total_calls_used`, `checkpoint_reason`, file FIFO, `allowed_tools`). Filtrable par `filter_type` (`"all" | "agent" | "council" | "phalanx" | "web"`). Le filtre `"agent"` englobe les sous-agents `delegate_to_agent`, `thread_databroker_*`, `thread_n8n_*`, `thread_deepresearch_*` et `dlg_img_*`.
  - `"collect"` : Lit la dernière production et les métadonnées des `target_ids` sans consommer d'appel LLM (`target_ids` accepte aussi les préfixes de groupe `ccl_*` et `phx_*`).
  - `"steer"` : Injecte une `directive` (`<ECHO_MESSAGE>` typé) dans la file FIFO de `target_ids` (dépilée entre deux tours d'outils) et modifie optionnellement `target_model_key` (`MODEL_*:level`, ou modèle nu qui ne réinitialise l'effort au nominal que si le modèle **change** par rapport au modèle courant du sous-agent — s'il reste identique, le niveau d'effort existant est conservé) et/ou `allowed_tools` (réservé aux supérieurs `can_delegate=True` ou à l'Orchestrateur). Lorsque l'appelant est un pair et que la cible est au repos, le réveil automatique post-tranche (`wake_box`) est programmé sans deadlock.
  - `"handoff"` : Opère un relais horizontal atomique vers une **cible unique** entre pairs (`Capitaine -> Capitaine`, `Hoplite -> Hoplite`, ou entre pairs d'une `cohort_id`) qui clôt la tranche de l'Appelant et renvoie la sortie du destinataire au Supérieur commun (`target_ids` à 1 élément + paramètre `handoff` structuré avec `acquis`, `ressources` et `mission` ; plafond strict de **4 relais** par Phalange). Un Supérieur (`Stratège` ou `Capitaine`) devant conserver la main pour vérifier et consolider les livrables de ses subordonnés DOIT utiliser `delegate_to_agent` ou `action="resume"` (et non `handoff`). Préserve le grade (`can_delegate`) du destinataire lorsque la cible est un `Capitaine` (`can_delegate=True`) et accepte `target_model_key` (`MODEL_*:level`) / `allowed_tools` depuis un supérieur.
  - `"resume"` : Relance `target_ids` (suite à `suspended_checkpoint`, `suspended_pare_alert` ou `pending_question`) pour une nouvelle tranche fraîche préservant le quota nominal de tranche de chaque cible (`15 tours / 300s` pour un `Stratège` ou un `Capitaine` `can_delegate=True`, `8 tours / 120s` pour un `Hoplite` ou agent standard ; avec `directive`, `target_model_key` `MODEL_*:level` et/ou `allowed_tools` optionnels). **Si `target_ids` contient plusieurs identifiants, les reprises s'exécutent simultanément en parallèle**.
  - `"suspend"` : Met en pause proprement (`status="suspended"`) à la fin du tour d'outil courant.
  - `"kill"` : Interrompt immédiatement l'exécution, scelle proprement l'historique d'outils et libère les ressources (ex: navigateur) sans supprimer l'historique.
  - `"summarize"` : Génère un résumé structuré en 4 sections de l'historique des `target_ids` sans les fermer.
  - `"close"` : Ferme les sessions `target_ids` et les bascule en archive lecture seule (`status="purged"`, invisible et non-adressable par Le Modèle, conservée 1440 minutes dans l'interface avant purge automatique ou suppression manuelle immédiate ; accepte un `sub_sid`, un `council_id`, un `phalanx_id` `phx_...` ou un `thread_web_...`).
  - **Pause ≠ `kill`/`close`** : Une session en pause (`suspended_*`) ne consomme aucun token et préserve son historique/cache ; `kill` et `close` sont définitifs et réservés aux sessions terminées ou en boucle stérile (ne jamais les utiliser comme pause temporaire).
  - `"purge_now"` : Supprime immédiatement et définitivement de la base de session une ou plusieurs sessions. **`target_ids` explicite est REQUIS** (sans `target_ids`, la purge peut affecter des sessions actives).
- **Codes d'erreur principaux (`error_code`)** : `hierarchy_forbidden` (action hors périmètre hiérarchique), `self_handoff` (relais vers soi-même), `target_purged` (session archivée/purgée non adressable), `handoff_limit_reached` (plafond de 4 relais atteint), `target_not_found`, `summarize_failed`, `resume_all_failed`.

### 3.3 Table Ronde Delphi (`consult_council`)
- **Contrainte d'environnement** : Réservé exclusivement à l'Orchestrateur principal.
- `question` : Problématique exacte soumise à la délibération du conseil.
- `participants` : Liste de `skill_id` existants (`List[str]`, maximum `7`, avec `len(participants) * multiplier >= 2`). Tous les `skill_id` DOIVENT exister (sinon Le Modèle DOIT appeler `manage_skills(action="forge", ...)` au préalable).
- `council_id: str` (**REQUIS**) : Identifiant choisi pour le conseil (ex: `"arch-review"`). Normalisé par `sanitize_echo_id` (caractères non alphanumériques hors `-_` retirés (ASCII `[a-zA-Z0-9_-]` recommandé), repli `"council"`), **`_` convertis en `-`**, puis tronqué à 36 caractères.
- `target_model` & `synthesis_model` : Modèles respectifs des participants (`MODEL_*:level`, défaut `"MODEL_PROMETHEUS:medium"`) et du synthétiseur (modèle pur, défaut `"MODEL_PROMETHEUS"`, synthèse exécutée en `high`). Le Modèle DOIT sélectionner au minimum `synthesis_model="MODEL_APOLLO"` lorsque les participants utilisent `MODEL_ZEPHYR`.
- `multiplier` : Facteur multiplicateur par `skill_id` (entier `1` à `5`, défaut `1`), permettant d'instancier plusieurs experts de même spécialité pour se contredire entre eux.
- `rounds` : Nombre de tours de délibération (min et défaut `3`, max `10`, sous le plafond strict `(len(participants) * multiplier) * rounds <= 60`), avec **3 tours d'outils par défaut (`0..6` via la Vanne d'`ECHO - Orchestration de conseil`) / 120s par round Delphi** (`0` = délibération pure sans outil). Un arrêt anticipé peut survenir automatiquement en cas d'unanimité complète des participants.
- `allowed_tools` (`Optional[List[str]]`, défaut `None`) : Restreint optionnellement les outils mis à disposition des experts du conseil.
- **Synthèse, Séance #2 & Clôture** :
  - Le Rapporteur clôt sa synthèse par la section **`### État du Consensus & Suites Éventuelles`**. Seul l'Orchestrateur principal détient l'autorité décisionnelle pour trancher ou lancer une Séance #2.
  - `close_on_finish` : `False` par défaut, permettant de relancer `consult_council` avec le même `council_id` pour mener une Séance #2 sans perte d'historique. Une fois la délibération achevée, Le Modèle DOIT appeler **`control_subagents(action="close", target_ids=[council_id])`**.
  - **Directive de restitution** : Le rapport de synthèse du conseil n'étant pas affiché directement à L'Utilisateur, Le Modèle principal DOIT en restituer la substance dans sa réponse.

### 3.4 Phalange Multi-Niveaux (`consult_phalanx`)
- **Contrainte d'environnement** : Réservé exclusivement à l'Orchestrateur principal.
- **Architecture hiérarchique** (profondeur max : 3 niveaux `Stratège` → `Capitaine` → `Hoplite`) :
  - **Niveau 1 — `Stratège`** (`strategist_model`, défaut `"MODEL_PROMETHEUS:medium"`, tranche **15 tours / 300s**) : Orchestre l'objectif global, déploie les subordonnés via `delegate_to_agent` et consolide le livrable final.
  - **Niveau 2 — `Capitaine` (optionnel)** (`can_delegate=True`, `worker_model`, défaut `"MODEL_APOLLO:medium"`, tranche **15 tours / 300s**) : Coordonne un sous-front complexe nécessitant plusieurs exécutants.
  - **Niveau 3 — `Hoplite`** (`can_delegate=False`, `worker_model`, défaut `"MODEL_APOLLO:medium"`, tranche **8 tours / 120s**) : Exécutant feuille spécialisé.
- **Paramètres clés** :
  - `objective` : Objectif global confié à la Phalange.
  - `strategist_model` (`"MODEL_PROMETHEUS:medium"` par défaut) & `worker_model` (`"MODEL_APOLLO:medium"` par défaut), au format `MODEL_*:level`.
  - `phalanx_id` (`Optional[str]`) : Identifiant optionnel passé **sans préfixe `phx_`** (normalisé par `sanitize_echo_id`, **`_` convertis en `-`**, repli `"phalanx"`, tronqué à 48 caractères, puis préfixé `phx_<id>` ; un préfixe `phx_` fourni à tort deviendrait `phx_phx-...`).
  - `close_on_finish` : `False` par défaut.
- **Coopération latérale, Relais `handoff` & Isolation Sandbox** :
  - Les membres d'une Phalange peuvent consulter leurs pairs (`status`, `collect`), injecter des directives (`steer`) et passer le relais horizontal entre pairs via `control_subagents(action="handoff", target_ids=[peer_sid], handoff=HandoffSpec(acquis=..., ressources=[...], mission=...))` (plafond de **4 relais** par Phalange).
  - Chaque sous-agent dispose d'une **isolation paresseuse** en écriture dans `sandbox/<sub_sid>/` (résolu automatiquement par les outils Codex et Sandbox) et **PEUT** lire ou exécuter directement les fichiers d'un pair dans `workspace="sandbox"` via `<peer_sid>/<fichier>` (et `/sandbox/<peer_sid>/<fichier>` dans `manage_sandbox`). Au sein d'une Phalange ou Cohorte (`phx_*`), l'espace collaboratif **`sandbox/<group_id>/`** (`notes/<sub_sid>.md` à rédacteur unique en lecture croisée libre, `shared/` consolidé sans écriture concurrente sur un même fichier) est accessible en lecture/écriture directe, avec étanchéité inter-Phalanges (écriture/suppression bloquée dans tout autre `phx_*`). Les sources RAG indexées en session par les membres `phx_*` sont lisibles en périmètre local par tout le groupe (hors `council` ; suppression strictement isolée à l'auteur `sub_sid`). L'usage de `codex/main` comme SAS de transit temporaire entre unités est **ABSOLUMENT INTERDIT**.
- **Gestion des sessions** :
  - Inspecter ou clore une Phalange (`phx_<id>`) via **`control_subagents(action="status", filter_type="phalanx")`** et **`control_subagents(action="close", target_ids=[phalanx_id])`**.
- **Gouvernance Coût Tokens & Accord Utilisateur** :
  - Une Phalange multiplie les contextes et les tours LLM : pour une tâche simple ou mono-front, Le Modèle DOIT privilégier `delegate_to_agent`.
  - Avant d'appeler `consult_phalanx`, Le Modèle DOIT obtenir l'accord préalable de L'Utilisateur (périmètre succinct et modèles envisagés, via `ask_user_input` ou validation directe), **sauf** si L'Utilisateur a explicitement demandé une Phalange, en mode `/goal`, ou en automatisation planifiée headless (`ask_user_input` interdit).
- **Clarifications & Escalade (`pending_question`)** :
  - Si le Stratège s'interrompt en `status="pending_question"` avec `QUESTION: <question précise>`, Le Modèle principal DOIT relayer la question à L'Utilisateur, puis reprendre le Stratège via **`control_subagents(action="resume", target_ids=["thread_phalanx_<id>_strategist"], directive="...")`**.

### 3.5 Collecteur de Données Spécialisé (`ask_data_broker`)
- **Contrainte d'environnement** : Autorisé pour l'Orchestrateur principal et les supérieurs hiérarchiques `can_delegate=True` (`Stratège` / `Capitaine`, `depth < 3`). **ABSOLUMENT INTERDIT** depuis un `Hoplite` feuille (`can_delegate=False`).
- `query` : Requête textuelle descriptive spécifiant les données externes précises à collecter (recherche Web ciblée, Identity Vault, exécution sur serveurs MCP et transfert vers le Cloud via `upload_file_to_drive`).
- `sub_sid` (`Optional[str]`, défaut `None`) : Identifiant explicite optionnel pour la session `thread_databroker_<hex8>` ou pour sa reprise.
- `cohort_id` (`Optional[str]`, défaut `None`) : Identifiant passé **sans préfixe `phx_`** (caractères non alphanumériques hors `-_` retirés (ASCII `[a-zA-Z0-9_-]` recommandé), **`_` convertis en `-`**, repli `"cohort"` → `phx_<id>` ; un préfixe `phx_` fourni à tort deviendrait `phx_phx-...`) rattachant la session à une Cohorte légère lorsqu'elle est invoquée hors d'un groupe hiérarchique parent.
- `allowed_tools` (`Optional[List[str]]`, défaut `None`) : Surcharge ou patch (`["*"]`, `["+outil", "-outil"]`, liste explicite) appliqué à la liste par défaut des outils du Data Broker (`list_identities_services`, `list_identities`, `list_mcp_functions`, `call_mcp_function`, `upload_file_to_drive`, `search_web`, `search_instant_answer`). *(Note : `manage_identity` et `ask_user_input` étant **ABSOLUMENT INTERDITS** en mode headless, toute collecte ou enregistrement de secret manquant DOIT être effectué par Le Modèle principal avant ou après la délégation).*
- **Session Persistée par Tranches** : Instancie une session `thread_databroker_<hex8>` exécutée par tranches coopératives de **8 tours d'outils / 120s** (pilotable et clôturable via `control_subagents` sous `filter_type="agent"`).
