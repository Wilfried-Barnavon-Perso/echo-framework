<RULE[Mise à Jour Documentaire (ECHO Framework)]>
1. **Vérité Absolue du Code** : Le code source est la SEULE source de vérité. Si la documentation contredit le code, la documentation est fausse. N'inventez jamais de concepts architecturaux (ex: fenêtres glissantes) non vérifiables dans l'état actuel du code.
2. **Intégrité Structurelle HTML** : Lors de la mise à jour des fichiers docs/*.html, il est STRICTEMENT INTERDIT de modifier, casser ou altérer la structure du DOM, les classes CSS, ou les identifiants. Seul le texte contenu dans les balises doit être amendé.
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
4. **Suites de Tests Hors-Prod (`.tmp_audit/tests/`)** : Toute suite de tests locale hors-production (tests unitaires, intégration, non-régression `.venv`) DOIT impérativement résider dans `.tmp_audit/tests/` (et jamais dans un répertoire `tests/` à la racine du dépôt).
5. **Hygiène & Veille `ECHO-UI` (`.tmp_audit/hygiene_owui/`)** : L'outillage local hors-Git d'hygiène et de veille d'`ECHO-UI` réside dans `.tmp_audit/hygiene_owui/` (`HYGIENE_POLICY.json`, `check-echo-hygiene.ps1`, `check-owui-news.ps1`, rapports dans `.tmp_audit/hygiene_owui/reports/`).
</RULE[Sources Externes (.tmp_audit)]>

<RULE[Internationalisation (ECHO Framework)]>
1. **Externalisation Obligatoire** : Toute chaîne visible par l'utilisateur (`ECHO-UI`, portails `auth`/`admin`/`user-manager`, toasts/statuts/erreurs backend) DOIT être externalisée via une clé canonique `echo.*` dans le catalogue unique `14-owui-libs/locales/{fr,en,es,de,it,pt}.json` (`$i18n.t` côté UI, `echo_i18n.t` côté Python/Portails), avec placeholders unifiés `{{var}}`.
2. **Parité des 6 Langues** : La rédaction source s'effectue en français (`fr.json`). Toute clé ajoutée ou modifiée DOIT être synchronisée dans les 6 langues du pack officiel (`fr`, `en`, `es`, `de`, `it`, `pt`, repli `en`) en `Phase N-2` (avant la `Phase N-1`), ou immédiatement en Voie Rapide.
3. **Invariants Techniques & Source Unique FR** : Les jetons protocolaires internes (`<REQUETE_UTILISATEUR>`, `AEC_*`, `[POSITION_STABILISEE]`, `[SATURATION_CONTEXTE]`, `hors_branche`, codes `M`/`F`/`X`) ainsi que les prompts système/sous-agents et `docs/*.html` DOIVENT demeurer invariants en rédaction source unique française (sans duplication multi-langues). Les scripts `*.sh` sont rédigés directement en anglais.
4. **Validation Automatique** : En `Phase N-1`, la vérification DOIT inclure `python -m unittest discover -s .tmp_audit/tests -p test_i18n_parity.py -v` garantissant la validité JSON UTF-8 sans BOM, la parité exacte des clés sur les 6 langues et l'intégrité des placeholders `{{var}}`.
</RULE[Internationalisation (ECHO Framework)]>
