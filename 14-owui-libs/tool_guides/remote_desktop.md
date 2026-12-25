---
domain_id: remote_desktop
version: 6.55.7.1
updated_at: 2026-12-21
name: Bureau Distant Souverain Windows (Observation & Pilotage)
description: Supervision visuelle/audio et pilotage d'un poste Windows appairé via list_desktop_devices, open_desktop_ui, observe_desktop et delegate_desktop_agent.
tools: [list_desktop_devices, open_desktop_ui, observe_desktop, delegate_desktop_agent]
keywords: [desktop, bureau, distant, remote, pc, windows, ecran, screen, souris, clavier, cliquer, observer, controler, audio, video, wasapi, fmp4]
quickstarts:
  list_desktop_devices: list_desktop_devices() — PC Windows distants appairés et modes actifs.
  observe_desktop: observe_desktop(query, device_id=None, ...) — observation ponctuelle audio/vidéo.
  open_desktop_ui: open_desktop_ui(device_id=None) — ouvre l'onglet Bureau distant.
  delegate_desktop_agent: delegate_desktop_agent(task_objective, device_id=None, ...) — sous-agent pilotage/observation bureau.
---

# MANUEL OPÉRATIONNEL : BUREAU DISTANT SOUVERAIN (`remote_desktop`)

## 1. MATRICE DES 6 MODES DE CONFIDENTIALITÉ
1. **`local_only`** *(Local Only, défaut à chaque connexion)* : Aucun flux UI, aucune console terminale, aucune observation IA ni action de contrôle autorisés (`clipboard_enabled=False`).
2. **`remote_console`** *(Remote Console)* : Consoles terminales distantes autorisées uniquement ; flux vidéo/audio UI et observation/pilotage Bureau IA intégralement bloqués (`desktop_remote_console`).
3. **`user_view`** *(User View)* : Flux live visible uniquement par L'Utilisateur dans ECHO-UI (sans HID UI, sans observation IA, sans contrôle IA).
4. **`agent_view`** *(Agent View)* : Observation IA autorisée (`ai_can_observe=True`), flux UI en lecture seule autorisé pour L'Utilisateur, aucune action motrice IA.
5. **`user_control`** *(User Control)* : Flux et contrôle HID UI autorisés pour L'Utilisateur, observation IA autorisée (`ai_can_observe=True`), actions motrices IA bloquées (`ai_can_control=False`).
6. **`agent_control`** *(Agent Control)* : Observation et pilotage complet autorisés pour Le Modèle (`ai_can_observe=True`, `ai_can_control=True`), incluant `desktop_click`, `desktop_move`, `desktop_drag`, `desktop_type_text`, `desktop_press_key`, `desktop_scroll`, `desktop_wait`, `desktop_list_monitors` et `desktop_select_monitor`.
7. **Switch `Clipboard` (`OFF` par défaut)** : En `OFF`, aucun transfert presse-papiers ne traverse Navigateur ↔ PC ni n'est exposé à l'IA (`423 desktop_clipboard_disabled`), tandis que `Ctrl+A`/`Ctrl+C`/`Ctrl+X`/`Ctrl+V` en interne sur Windows restent fonctionnels. `clipboard_enabled` est réinitialisé à `False` et bloqué sur **`local_only` ET `remote_console`** (`desktop_remote_console`, HTTP 423). En `ON` (activé par L'Utilisateur sur un mode `>= user_view`), la synchronisation bidirectionnelle Navigateur ↔ PC est active en `user_control` et les outils IA `desktop_clipboard_write` / `desktop_clipboard_read` sont exposés uniquement en `agent_control`.
8. **Souveraineté Humaine Absolue** : Il est **ABSOLUMENT INTERDIT** au Modèle ou à tout Sous-Agent de modifier le mode ou l'état `Clipboard` d'un poste distant. Seul L'Utilisateur peut basculer de mode depuis **ECHO-UI** (onglet **`Bureau distant`** — incluant le bouton rapide **`Reprendre la main`** qui bascule vers **`User View`** lorsque Le Modèle pilote en **`Agent Control`** — ou **`Espace de travail → Bureau distant`**, où le sélecteur n'apparaît que lorsque le poste est en ligne) ou via le **Tray Windows** (**`Ctrl+Alt+Shift+P`**, qui met immédiatement l'agent en Pause — déconnexion complète ; seul L'Utilisateur physiquement sur le PC peut reconnecter depuis le Tray Windows). Tout changement de mode effectué depuis ECHO-UI déclenche une notification Windows sur le poste, et toute modification effectuée depuis le PC déclenche un toast dans ECHO-UI.
9. **Bail exclusif par conversation (`bound_chat_id`) & Suspension immédiate de tranche** : Une seule conversation à la fois détient l'accès IA en mode `agent_view`, `user_control` ou `agent_control`. Toute autre conversation recevant le code `desktop_bound_to_other_chat` est bloquée : Le Modèle DOIT demander à L'Utilisateur de transférer le bail en cliquant sur **`Utiliser ici`** dans l'onglet **`Bureau distant`** de la conversation courante, ou de libérer le bail en repassant le poste en **`Local Only`**, **`Remote Console`** ou **`User View`**. Toute bascule en `local_only`, `user_view`, `remote_console`, `desktop_bound_to_other_chat` ou `desktop_offline` pendant `delegate_desktop_agent` suspend immédiatement la tranche (`status="suspended"` avec le `checkpoint_reason` correspondant).
10. **Session verrouillée (`session_locked`)** : `session_locked=True` signifie que l'écran de verrouillage Windows est affiché. L'observation reste autorisée (avec avertissement : l'image ne montre pas le bureau), mais toute action motrice échoue avec `desktop_session_locked`. Le Modèle DOIT demander à L'Utilisateur un déverrouillage physique ; il est **ABSOLUMENT INTERDIT** de tenter de saisir un mot de passe.
11. **Clavier et terminaux Windows** : `desktop_type_text` sert uniquement au texte littéral (les retours à la ligne valident par Entrée). Toute touche spéciale ou combinaison (`enter`, `ctrl+c`, `home`, `end`, `left`/`right`/`up`/`down`, `pageup`, `esc`, `tab`, `f1`-`f12`) DOIT passer par `desktop_press_key` (avec `repeat` pour répéter un déplacement). Ne jamais envoyer `^C`, `^M` ou une séquence ANSI en texte.

---

## 2. SÉQUENCE NOMINALE D'INTERVENTION
1. **`list_desktop_devices()`** : Inventorie les postes appairés, leur état de disponibilité (`online`, `mode`), les droits `ai_can_observe` / `ai_can_control`, l'état du presse-papiers (`clipboard_enabled`), l'état de verrouillage (`session_locked`), leurs écrans (`monitor_id`, `monitors`), l'état du jeton et l'état du bail de conversation (`bound_to_this_chat` / `bound_to_other_chat`).
2. **`open_desktop_ui(device_id=None)`** *(optionnel, interdit en sous-agent headless)* : Ouvre l'onglet natif **`Bureau distant`** dans ECHO-UI pour permettre à L'Utilisateur de suivre en temps réel ou de modifier le mode (retourne `error_code="headless_blocked"` en contexte headless, ainsi que `device_not_found` ou `desktop_revoked`).
3. **`observe_desktop(query, device_id=None, duration_sec=5.0, fps=1.0, include_audio=True, monitor_id=None)`** :
   - Observation ponctuelle directe en **1 tour sans sous-agent** (extrait vidéo + audio système WASAPI fMP4 en RAM, plafond `30 MiB` et `[0.5, 120.0]s`, `fps` `[0.01, 24.0]`).
   - À privilégier pour lire une vidéo, écouter l'audio système ou vérifier l'état dynamique du poste sans nécessiter d'actions souris/clavier.
4. **`delegate_desktop_agent(task_objective, device_id=None, sub_sid=None, cohort_id=None, target_model_key="MODEL_APOLLO")`** :
   - Lance un Sous-Agent supervisé (`thread_desktop_*`) pour les missions multi-tours (clics, saisies, vérifications séquentielles) par tranches coopératives de **8 tours d'outils / 120s**.
   - Si le poste est en `local_only`, `remote_console`, `user_view` ou hors ligne, Le Modèle DOIT demander explicitement à L'Utilisateur d'activer **`Agent View`**, **`User Control`** ou **`Agent Control`** avant d'observer ou de déléguer.
   - `cohort_id` (`Optional[str]`, défaut `None`) : Identifiant passé **sans préfixe `phx_`** (caractères non alphanumériques hors `-_` retirés (ASCII `[a-zA-Z0-9_-]` recommandé), **`_` convertis en `-`**, repli `"cohort"` → `phx_<id>` ; un préfixe `phx_` fourni à tort deviendrait `phx_phx-...`) rattachant la session à une Cohorte légère lorsqu'elle est invoquée hors d'un groupe hiérarchique parent.
   - `target_model_key` attend un modèle nu (`MODEL_ZEPHYR`, `MODEL_APOLLO`, `MODEL_PROMETHEUS`, `MODEL_ATHENA`) ; l'effort de réflexion est piloté dynamiquement (`medium` en action, `high` en inspection/synthèse).
5. **Supervision de session (`control_subagents`)** :
   - Reprendre après suspension (`status="suspended"`, `checkpoint_reason` tel que `suspended_checkpoint`, `local_only`, `user_view`, `remote_console`, `desktop_bound_to_other_chat` ou `desktop_offline`) ou changement de mode corrigé : `control_subagents(action="resume", target_ids=[sub_sid], directive="...")`.
   - Clôturer une session terminée : `control_subagents(action="close", target_ids=[sub_sid])`.

---

## 3. PRÉCISION VISUELLE & AUDIO DU SOUS-AGENT
- **Coordonnées normalisées `0..1000`** : `(0, 0)` en haut-gauche, `(1000, 1000)` en bas-droite du moniteur actif.
- **Zoom HD natif** : `desktop_screenshot(region=[x1, y1, x2, y2])` pour lire tout texte fin ou cible dense avant de cliquer.
- **Capture post-action opt-in (`return_screenshot`)** : `False` par défaut sur les actions `desktop_control` (incluant `desktop_clipboard_write` et `desktop_clipboard_read` lorsque le switch `Clipboard = ON`), `desktop_list_monitors` et `desktop_select_monitor` (aucun retour visuel automatique). Passer `return_screenshot=True` pour capturer et joindre l'image post-action (avec calcul de `screen_changed`).
- **Observation audiovisuelle (`desktop_observe`)** : Capture fMP4 + audio WASAPI en RAM (`[0.5, 120.0]s`, `fps` `[0.01, 24.0]`), utilisable seule ou couplée dans le même tour à des actions mutantes pour analyser leur effet en un rapport textuel horodaté.
