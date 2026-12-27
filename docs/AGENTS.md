# CHARTE DOCUMENTAIRE USAGER, TRANSPARENCE & CONFORMITÉ NORMATIVE (`docs/`)

> **Version :** `v6.69.8.1` | **Périmètre :** Intégralité du répertoire `docs/` (`*.html`, `nav.js`, `style.css`, `images/`).
> **Norme d'énonciation :** Français formel impersonnel, haut ratio signal/bruit, opérateurs normatifs stricts (`DOIT`, `PEUT`, `ABSOLUMENT INTERDIT`).

## 1. Finalité et Public Cible

La documentation HTML (`docs/*.html`) **DOIT** être conçue à 100 % pour l'**Usager** et le **Déployeur responsable**.

Elle a pour finalité exclusive d'exposer avec clarté, sobriété et transparence :
- la philosophie, l'histoire, les valeurs et la démarche de conception d'ECHO ;
- le fonctionnement compréhensible du système sans prérequis d'ingénierie interne ;
- la psychologie du dialogue, les commandes, les modes de pensée et les parcours guidés ;
- les capacités concrètes, leurs périmètres et leurs garde-fous de permissions ;
- la gouvernance sobre dans l'esprit **ISO/IEC 42001** et la conformité légale (**RGPD** et **AI Act**).

## 2. Suppression Définitive de l'Encart Technique

- L'ancien encart technique `<details class="tech-spec" id="dossier-ingenierie">` ainsi que toute variante `tech-spec` ou `dossier-ingenierie` sont **ABSOLUMENT INTERDITS** dans `docs/*.html`.
- Aucun bloc dépliable de spécifications internes d'infrastructure, de réseau ou de code ne **DOIT** être réintroduit.

## 3. Interdiction Absolue du Jargon Technique Interne

Il est **ABSOLUMENT INTERDIT** de mentionner dans `docs/*.html` :
- les noms ou extensions de fichiers de code source internes (`.py`, `.svelte`, `.ts`) ;
- les noms ou extensions de bases de données locales (`.db`, `SQLite WAL`, `SAVEPOINT`) ;
- les détails d'adressage IPAM ou ponts réseau Docker (`10.20.*`, `br-echo-*`) ;
- les primitives internes d'isolation ou de transport (`runsc`, `bwrap`, `UCTP`).

**Exceptions strictes :**
1. **`16_heberger_son_espace.html`** : **PEUT** exposer les commandes publiques d'installation et d'entretien destinées au déployeur responsable.
2. **`22_credits_licences.html`** : **DOIT** citer les noms officiels des projets, crédits et licences open-source tiers.

## 4. Identité Officielle

- L'acronyme officiel **`ECHO`** signifie **Espace Cognitif Heuristique Opérationnel**.
- L'assistante est désignée par le nom propre **Écho** et accordée exclusivement au **féminin**.

## 5. Règles Symboliques et Éditoriales Impératives

- **Socle fondateur :** La présentation de la genèse **DOIT** s'articuler autour des **5 constats** fondateurs et présenter la gouvernance **ISO/IEC 42001**, l'**AI Act** et le **RGPD** comme socle de confiance.
- **Allégorie fondatrice :** La métaphore de la **nymphe Écho** et du **reflet dans l'eau** **PEUT** être mobilisée pour illustrer la posture de dialogue et de résonance honnête. Il est **ABSOLUMENT INTERDIT** de citer « **Narcisse** » sous quelque forme que ce soit.
- **Panthéon grec :** Les figures du Panthéon sont ancrées exclusivement dans la philosophie critique et l'esprit des Lumières. Il est **ABSOLUMENT INTERDIT** de dévoiler les clés implicites (telles que Dionysos, le vin ou la distillation).
- **Maturation historique :** Le récit d'évolution vers la `v6` **DOIT** suivre une progression en **4 étapes** conceptuelles, avec **ZÉRO date inventée** et **ZÉRO numéro `v1..v5` inventé**.

## 6. Vocabulaire Identitaire Normatif

Tout Principe, Protocole ou concept fondamental du Kernel **DOIT** être introduit et nommé par son **nom français complet suivi de son sigle** :

- `MPDI` — Méta-Principe de Définition et d'Identité
- `MPAH` — Méta-Principe d'Arbitrage Hiérarchique
- `MPSI` — Méta-Principe de Sécurité et d'Intégrité
- `MPNR` — Méta-Principe de Neutralité et de Responsabilité
- `PGCU` — Principe de Gestion du Contexte Unifié
- `PARE` — Principe d'Agentivité et de Raisonnement Efficients
- `PRAF` — Principe de Rigueur Analytique et Factuelle
- `PACP` — Principe d'Alignement Cognitif et Préférentiel
- `PRAC` — Principe de Rétrospective et d'Amélioration Continue
- `PCI` — Protocole de Communication Interne
- `PCD` — Protocole de Cognition Dynamique
- `POE` — Protocole d'Orchestration et d'Exécution
- `AEC` — Artéfacts Environnementaux Contextuels

## 7. Directive SNT (Zéro Marketing)

- Le ratio Signal/Bruit **DOIT** être maximal sur l'ensemble des pages.
- Tout adjectif promotionnel, superlatif, promesse invérifiable ou formulation commerciale est **ABSOLUMENT INTERDIT**.
- Le ton **DOIT** demeurer clair, direct, pédagogique, sobre et factuel.

## 8. Politique Visuelle & Protection des Données Personnelles (PII)

- **Couverture visuelle :** Les guides **DOIVENT** combiner des séquences en action, des vues de configuration et des zooms recadrés (`v6_zoom_*.png`) intégrés via les composants dédiés `.zoom-grid`, `.figure-zoom` et `.zoom-badge`.
- **Protection PII :** Chaque capture d'écran **DOIT** subir un double floutage des données personnelles et sensibles, vérifié visuellement image PNG par image PNG avant validation.
- **Parité stricte des médias :** La bijection entre les images référencées dans `docs/*.html` et les fichiers présents dans `docs/images/` **DOIT** être exacte (`UNUSED = []`, `MISSING = []`).

## 9. Architecture Officielle des 26 Pages en 4 Univers

La structure documentaire comporte **26 pages HTML** (`index.html` + `01..25`) réparties en **4 Univers**, en bijection stricte avec `docs/nav.js` (`v6.69.8.1`).

### Univers I — Comprendre Écho
1. `index.html` — Accueil
2. `01_histoire_philosophie_valeurs.html` — 1. Histoire, Philosophie & Valeurs
3. `02_architecture_transparente.html` — 2. Architecture & Fonctionnement Transparent

### Univers II — Dialoguer & Réfléchir
4. `03_manuel_prise_en_main.html` — 3. Prise en Main & Premiers Échanges
5. `04_art_du_dialogue_prompts.html` — 4. Psychologie du Dialogue, Modes & Commandes
6. `05_parcours_guide.html` — 5. Parcours Guidé en Situation Réelle
7. `06_espace_visuel_hud.html` — 6. L'Espace de Travail & les Volets Interactifs
8. `07_cognition_paliers.html` — 7. Modes de Pensée, Panthéon & Véracité
9. `08_side_chat_contexte_long.html` — 8. Apartés (Side-Chat) & Longues Sessions

### Univers III — Agir & Créer
10. `09_panorama_capacites.html` — 9. Panorama des Capacités & Permissions
11. `10_planification_execution.html` — 10. Planifier, Programmer & Applications
12. `11_terminaux_transferts_bureau.html` — 11. Consoles, Transferts & Bureau Distant
13. `12_recherche_navigation_web.html` — 12. Recherche Vérifiée, Web & Cartographie
14. `13_studio_visuel_codex.html` — 13. Studio Visuel, Imagerie & Éditeur Codex
15. `14_memoire_styles_ecriture.html` — 14. Mémoire Durable, Documents & Styles
16. `15_equipes_agents_automatisations.html` — 15. Sous-Agents, Conseil de Delphes & Automatisations

### Univers IV — Gouverner & Cadre Normatif
17. `16_heberger_son_espace.html` — 16. Héberger & Entretenir son Espace Écho
18. `17_configurer_moteurs_quotas.html` — 17. Configurer ses Moteurs d'IA & Budgets
19. `18_gouvernance_qualite_audit.html` — 18. Gouvernance ISO 42001 & Évaluations
20. `19_donnees_appareils_compte.html` — 19. Mes Données, Appareils & Portail Personnel
21. `20_traitement_local_appareil.html` — 20. Traitement Local sur l'Appareil & Voix
22. `21_glossaire_concepts.html` — 21. Glossaire des Concepts & Principes
23. `22_credits_licences.html` — 22. Crédits & Licences Open-Source
24. `23_registre_audit_confidentialite.html` — 23. Registre d'Audit & Confidentialité
25. `24_mentions_legales_cgu_rgpd.html` — 24. Mentions Légales, CGU & RGPD
26. `25_registre_risques_ai_act.html` — 25. Registre des Risques (AI Act / ISO 42001)

### Composants CSS Dédiés (`docs/style.css` `v6.69.8.1`)
La mise en forme repose exclusivement sur les classes dédiées de `docs/style.css` (aucun style inline) : `.zoom-grid`, `.figure-zoom`, `.zoom-badge`, `.journey-steps`, `.principle-card`, `.value-pills`, `.page-nav`.

## 10. Véracité Absolue (Single Source of Truth)

- Toute affirmation factuelle, capacité fonctionnelle, limite ou règle de gouvernance décrite dans `docs/*.html` **DOIT** être vérifiée sur le code source réel du dépôt (et les `AGENTS.md` locaux correspondants).
- Toute invention, extrapolation ou promesse non prouvée par l'état actuel du code est **ABSOLUMENT INTERDITE** et **DOIT** être corrigée ou retirée immédiatement.
