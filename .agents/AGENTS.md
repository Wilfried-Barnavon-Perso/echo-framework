<RULE[Mise à Jour Documentaire (ECHO Framework)]>
1. **Vérité Absolue du Code** : Le code source est la SEULE source de vérité. Si la documentation contredit le code, la documentation est fausse. N'inventez jamais de concepts architecturaux (ex: fenêtres glissantes) non vérifiables dans l'état actuel du code.
2. **Intégrité Structurelle & Charte Documentaire (`docs/AGENTS.md`)** : Toute intervention sur `docs/*.html` DOIT respecter intégralement la Charte `docs/AGENTS.md` (`v6.69.8.1`) : interdiction stricte de `<details class="tech-spec">` / `dossier-ingenierie`, maintien de l'intégrité structurelle de la norme à 26 pages en 4 Univers, et parité stricte `docs/nav.js` et `docs/images/` (`UNUSED = []`, `MISSING = []`).
3. **Directive SNT (Zéro Marketing)** : Le ratio Signal/Bruit doit être maximal. Purgez tout adjectif promotionnel, superlatif ou formulation évasive. Adoptez un ton impersonnel, direct, académique et strictement technique. *(Exception : Le fichier `README.md` est exempté de cette règle et doit conserver un ton impactant, vitrine et "marketing").*
</RULE[Mise à Jour Documentaire (ECHO Framework)]>

<RULE[Méthodologie Top-Down (Anti-Vibe-Coding)]>
1. **L'Analyse Précède l'Action** : Face à toute demande de modification, de conception ou de débogage complexe sur le framework ECHO, tu DOIS systématiquement commencer par une phase d'analyse (recherche dans les fichiers, compréhension de l'architecture).
2. **Interdiction de Coder Sans Plan** : Ne génère, ne modifie et n'écris AUCUN code métier sans avoir préalablement soumis un plan d'implémentation (HLD, algorithme) à l'Utilisateur.
3. **Attente de Validation** : Une fois ton plan ou ton analyse exposée, arrête-toi et attends l'approbation explicite de l'Utilisateur (ex: "OK", "Fais-le") avant de déclencher des outils de modification de fichiers (`replace_file_content`, `write_to_file`).
</RULE[Méthodologie Top-Down (Anti-Vibe-Coding)]>

<RULE[Sources Externes (.tmp_audit)]>
1. **Inspection Externe** : Le dossier `.tmp_audit/` permet de télécharger et d'inspecter, en lecture seule, du code tiers ou de la documentation (API, manuels développeur, etc.) lorsque c'est utile.
2. **Open WebUI** : Le code source d'Open WebUI est disponible dans `.tmp_audit/` en lecture seule.
3. **Scripts de Tâches** : Tout script créé pour exécuter une tâche ponctuelle (audit, diagnostic, extraction) DOIT être placé dans `.tmp_audit/`.
4. **Suites de Tests Hors-Prod (`ci/no_regress_tests/`)** : Toute suite de tests anti-régression hors-production (tests unitaires, intégration, Vitest, scripts) DOIT résider dans `ci/no_regress_tests/` (versionnée et exécutée en CI via `.github/workflows/ci.yml`). `.tmp_audit/` reste réservé aux miroirs externes, diagnostics ponctuels, `hygiene_owui/` et secrets locaux.
5. **Hygiène & Veille `ECHO-UI` (`.tmp_audit/hygiene_owui/`)** : L'outillage local hors-Git d'hygiène et de veille d'`ECHO-UI` réside dans `.tmp_audit/hygiene_owui/` (`HYGIENE_POLICY.json`, `check-echo-hygiene.ps1`, `check-owui-news.ps1`, rapports dans `.tmp_audit/hygiene_owui/reports/`).
6. **Environnement Virtuel Python Local (`.tmp_audit/.venv_functional/`)** : Aucun dossier `.venv/` n'existe à la racine du dépôt. L'interpréteur de référence pour les tests et linters locaux est `.tmp_audit\.venv_functional\Scripts\python.exe` (Python `3.13.14`, `flake8 7.5.0`, dépendances complètes de test/lint) ; toute référence générique à `.venv\Scripts\python.exe` dans le protocole global DOIT être mappée sur ce chemin sur ce dépôt. Pour les appels `unittest` ciblés hors `discover -s ci/no_regress_tests`, définir `PYTHONPATH=ci/no_regress_tests` (résolution de `_test_isolation`).
7. **Registre de Dette Technique** : Le suivi consolidé des écarts et dettes techniques est maintenu dans `.agents/ETAT_DETTE_TECHNIQUE.md`.
</RULE[Sources Externes (.tmp_audit)]>

<RULE[Internationalisation (ECHO Framework)]>
1. **Externalisation Obligatoire** : Toute chaîne visible par l'utilisateur (`ECHO-UI`, portails `auth`/`admin`/`user-manager`, toasts/statuts/erreurs backend) DOIT être externalisée via une clé canonique `echo.*` dans le catalogue unique `14-owui-libs/locales/{fr,en,es,de,it,pt}.json` (`$i18n.t` côté UI, `echo_i18n.t` côté Python/Portails), avec placeholders unifiés `{{var}}`.
2. **Parité des 6 Langues** : La rédaction source s'effectue en français (`fr.json`). Toute clé ajoutée ou modifiée DOIT être synchronisée dans les 6 langues du pack officiel (`fr`, `en`, `es`, `de`, `it`, `pt`, repli `en`) en `Phase N-2` (avant la `Phase N-1`), ou immédiatement en Voie Rapide.
3. **Invariants Techniques & Source Unique FR** : Les jetons protocolaires internes (`<REQUETE_UTILISATEUR>`, `AEC_*`, `[POSITION_STABILISEE]`, `[SATURATION_CONTEXTE]`, `hors_branche`, codes `M`/`F`/`X`) ainsi que les prompts système/sous-agents et `docs/*.html` DOIVENT demeurer invariants en rédaction source unique française (sans duplication multi-langues). Les scripts `*.sh` sont rédigés directement en anglais.
4. **Validation Automatique** : En `Phase N-1`, la vérification DOIT inclure `python -m unittest discover -s ci/no_regress_tests -p test_i18n_parity.py -v` garantissant la validité JSON UTF-8 sans BOM, la parité exacte des clés sur les 6 langues et l'intégrité des placeholders `{{var}}`.
</RULE[Internationalisation (ECHO Framework)]>

<RULE[Validation CI Avant Push]>
Avant tout `git push` vers `dev` ou `main`, les contrôles CI définis dans `ci/AGENTS.md` (alignés sur `.github/workflows/ci.yml` : `audit_kiss_ssot.py`, suite `unittest` de `ci/no_regress_tests/`, `test_echo_firewall.sh` si pare-feu touché, et suites Vitest si UI/TS touchés) **DOIVENT** être verts afin d'éviter les alertes GitHub inutiles.
</RULE[Validation CI Avant Push]>

<RULE[Version UI & Rechargement Client (ECHO-UI)]>
1. **Incrément Obligatoire** : Toute modification sous `16-docker-echo-webui/` (`src/`, `static/`, `svelte.config.js`, `vite.config.ts`, `scripts/`, ou `backend/`) **DOIT** incrémenter `16-docker-echo-webui/UI_VERSION` (format `A.B.C.X`, UTF-8 LF **sans saut de ligne final**).
2. **Alignement SSOT** : `scripts/build-info.js::resolveUiVersion()` est le lecteur unique partagé par `svelte.config.js` (`/_app/version.json`) et `vite.config.ts` (`APP_VERSION`), tandis que `backend/open_webui/env.py` lit `UI_VERSION` pour `/api/version`. `LABEL version="A.B.C.X"` dans `16-docker-echo-webui/Dockerfile` et la référence `UI_VERSION` dans `16-docker-echo-webui/AGENTS.md` **DOIVENT** être maintenus strictement alignés sur `UI_VERSION` (contrôlé par `test_ui_version_and_dockerfile_aligned` dans `ci/no_regress_tests/test_visual_engines_html.py`).
3. **Finalité** : Ce bump est indispensable pour invalider les caches du Service Worker (`echo-immutable-${version}`, `echo-static-${version}`) et déclencher le rechargement automatique du client (`+layout.svelte`).
</RULE[Version UI & Rechargement Client (ECHO-UI)]>

<RULE[Politique des Messages de Statut UI (EchoEvents)]>
1. **Format Modèle SSOT** : Tout message de statut UI mentionnant un modèle DOIT passer par `engines.helpers.format_model_status_display` (ou `format_logical_model_label` pour un palier seul) en utilisant `EngineSpec.short_name` obligatoire (incluant `#N` sur les multi-instances). Format normatif : `<Palier> · <short_name> - <modèle> [- <thinking>] [- <prio>]`.
2. **Protocole Strict à 3 Clés (`EchoEvents`)** : Tous les statuts backend passent exclusivement par `14-owui-libs/echo_events.py` avec les 3 clés sémantiques :
   - `events.major(msg)` : jalon durable cumulé et persisté en SQLite (`done=True`, `kind="major"`, sans `...`).
   - `events.running(msg)` : étape en cours temps réel (slot unique WebSocket, **non persisté en SQLite**, remplacé à la volée, auto-effacé via `events.clear_running()` en `finally` de filtre, de lot d'outils et de Pipe).
   - `events.error(msg)` : erreur opérationnelle réelle (infra/inférence) cumulée, persistée et affichée sous les `major` dans `StatusHistory.svelte`.
3. **Interdictions** : Appel brut `events.status(...)` hors compatibilité interne, messages de clôture `"xxx terminé."`, plomberie cognitive interne, gardes de validation d'arguments destinées au LLM, et ellipses à 4+ points (`....`).
</RULE[Politique des Messages de Statut UI (EchoEvents)]>
