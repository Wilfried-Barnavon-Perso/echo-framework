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
