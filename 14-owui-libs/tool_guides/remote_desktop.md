---
domain_id: remote_desktop
version: 6.39.0.1
updated_at: 2026-12-08
name: Bureau Distant Souverain Windows (Observation & Pilotage)
description: Supervision visuelle/audio et pilotage d'un poste Windows appairé via list_desktop_devices, open_desktop_ui et delegate_desktop_agent.
tools: [list_desktop_devices, open_desktop_ui, delegate_desktop_agent]
keywords: [desktop, bureau, distant, remote, pc, windows, ecran, screen, souris, clavier, cliquer, observer, controler, audio, wasapi]
---

# MANUEL OPÉRATIONNEL : BUREAU DISTANT SOUVERAIN (`remote_desktop`)

## 1. MATRICE DES 3 MODES DE CONFIDENTIALITÉ
1. **`private`** (défaut à chaque connexion) : Aucune lecture d'écran, capture audio ni action de contrôle n'est autorisée pour Le Modèle.
2. **`observe`** (lecture seule) : Autorise `desktop_screenshot` (avec zoom HD optionnel), `desktop_list_monitors`, `desktop_select_monitor` et `desktop_capture_audio`. Toute action motrice (souris, clavier, presse-papiers) est bloquée.
3. **`control`** (lecture + écriture) : Autorise en plus `desktop_click`, `desktop_move`, `desktop_drag`, `desktop_type_text`, `desktop_press_key`, `desktop_scroll`, `desktop_wait` et `desktop_clipboard_write`.
4. **Souveraineté Humaine Absolue** : Il est **ABSOLUMENT INTERDIT** au Modèle ou à tout Sous-Agent de modifier le mode d'un poste distant. Seul L'Utilisateur peut basculer entre `private`, `observe` et `control` depuis **ECHO-UI** (onglet **`Bureau distant`** ou **`Espace de travail → Bureau distant`**) ou via le **Tray Windows** (**`Ctrl+Alt+Shift+P`**).

---

## 2. SÉQUENCE NOMINALE D'INTERVENTION
1. **`list_desktop_devices()`** : Inventorie les postes appairés, leur état `online`, leur `mode` actif, leurs écrans et l'état du jeton.
2. **`open_desktop_ui(device_id=None)`** *(optionnel, interdit en sous-agent headless)* : Ouvre l'onglet natif **`Bureau distant`** dans ECHO-UI pour permettre à L'Utilisateur de suivre en temps réel ou de modifier le mode.
3. **`delegate_desktop_agent(task_objective, device_id=None, sub_sid=None, cohort_id=None, target_model_key="MODEL_APOLLO")`** :
   - Lance un Sous-Agent supervisé (`thread_desktop_*`) par tranches coopératives de **8 tours d'outils / 120s**.
   - Si le poste est en mode `private` ou hors ligne, Le Modèle DOIT demander explicitement à L'Utilisateur d'activer **`Observer`** ou **`Contrôler`** avant de déléguer.
   - `target_model_key` attend un modèle nu (`MODEL_ZEPHYR`, `MODEL_APOLLO`, `MODEL_PROMETHEUS`, `MODEL_ATHENA`) ; l'effort de réflexion est piloté dynamiquement (`low` en action, `high` en inspection/synthèse).
4. **Supervision de session (`control_subagents`)** :
   - Reprendre après `suspended_checkpoint` ou passage en mode `private` corrigé : `control_subagents(action="resume", target_ids=[sub_sid], directive="...")`.
   - Clôturer une session terminée : `control_subagents(action="close", target_ids=[sub_sid])`.

---

## 3. PRÉCISION VISUELLE & AUDIO DU SOUS-AGENT
- **Coordonnées normalisées `0..1000`** : `(0, 0)` en haut-gauche, `(1000, 1000)` en bas-droite du moniteur actif.
- **Zoom HD natif** : `desktop_screenshot(region=[x1, y1, x2, y2])` pour lire tout texte fin ou cible dense avant de cliquer.
- **Capture audio système (WASAPI)** : `desktop_capture_audio(duration_sec=...)` strictement bornée à **`1..20` secondes** (`<= 20s`).
