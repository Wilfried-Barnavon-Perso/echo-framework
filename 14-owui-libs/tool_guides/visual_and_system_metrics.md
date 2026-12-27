---
domain_id: visual_and_system_metrics
version: 6.69.3.1
updated_at: 2026-12-27
name: Moteur de Rendu Visuel Interactif (ECHO Visual), Génération d'Images & Jauge de Contexte
description: "Génération et retouche d'images (generate_image, close_image_session), visualisations et schémas interactifs (generate_rich_visualization : 8 moteurs 2D/3D & HTML/JS interactif) et surveillance de la charge du contexte (get_context_load)."
tools: [generate_rich_visualization, generate_image, close_image_session, get_context_load]
keywords: [image, photo, illustration, drawing, dessin, generer_image, edit_image, retouche, aspect_ratio, image_size, background, transparent, review, filename_no_ext, dlg_img, generated, visualization, visualisation, diagram, chart, schema, 3d, graph, graphique, html, widget, interactif, canvas, simulateur, echarts, mermaid, mindmap, markmap, science, bio, chem, svg, context, contexte, tokens, context_load, compact, compacter, compaction]
quickstarts:
  generate_rich_visualization: generate_rich_visualization(intention, donnees_contextuelles, moteur=None) — visualisation HTML/ECharts/Plotly/Mermaid/3D.
  generate_image: generate_image(prompt, filename_no_ext, ...) — génération ou retouche d'image PNG (contrôle qualité optionnel).
  close_image_session: close_image_session(sub_sid) — clôture la session d'imagerie validée.
---

# MANUEL OPÉRATIONNEL : MOTEUR VISUEL, IMAGERIE & JAUGE DE CONTEXTE (`visual_and_system_metrics`)

## 1. VISUALISATIONS ET SCHÉMAS INTERACTIFS (`generate_rich_visualization`)
- **Contrainte d'environnement** : Réservé au Modèle principal (**ABSOLUMENT INTERDIT depuis un Sous-Agent headless**). Le rendu interactif (soumis à contrôle qualité multimodal automatique) est déployé directement dans l'Iframe du message.
- **Arbitrage Cartes & Applications** :
  - **`search_show_maps`** (`web_search_and_browsing`) : Outil **unique** pour toute cartographie (lieux réels, adresses, horaires, itinéraires `origin`/`destination`/`travel_mode` tracés, ou cartes personnalisées à partir de `markers`/`polylines` GPS).
  - **`generate_rich_visualization(moteur="html")`** : Réserver aux widgets **inline compacts** mono-objectif (au plus une barre de contrôle compacte, sans boîtes scrollables imbriquées ni barres de filtres empilées) 100 % client-side sans réseau dans le fil du message.
  - **`manage_sandbox` + `echo_monitor`** (`code_and_files`) : Basculer vers l'onglet **`Applications`** dès que l'interface exige plusieurs onglets, recherche + filtres + listes longues, ou un backend Python/Node/TypeScript/Go, dépendances externes, WebSocket ou accès fichiers Codex.
- **Interdiction de Redondance Markdown** : Lorsque `generate_rich_visualization` réussit (`"status": "success"`), il est **ABSOLUMENT INTERDIT** de reproduire le diagramme, graphique ou schéma en Markdown dans la réponse (aucun bloc ```` ```mermaid ````, ```` ```svg ````, code source ou schéma ASCII redondant). L'Iframe interactive porte déjà le rendu ; Le Modèle DOIT se limiter à un bref commentaire ou légende.
- **Spécifications des Paramètres** :
  - `intention` (`str`, requis) : Objectif précis du rendu visuel attendu (ex: `"Comparer l'évolution trimestrielle du CA et de la marge sous forme de graphique mixte barres/lignes"`).
  - `donnees_contextuelles` (`str`, requis) : **Intégralité des données métier brutes** (chiffres, séries, nœuds, relations, coordonnées, chronologie, code PDB/CID ou SMILES) nécessaires à la construction du visuel. Pour `moteur="html"`, Le Modèle DOIT fournir les données, paramètres et comportements souhaités sans rédiger le code HTML/JS (le générateur interne le produit). Le générateur interne n'ayant pas accès à l'historique de la conversation, aucune donnée ne doit être sous-entendue. Il est ABSOLUMENT INTERDIT d'y écrire le code technique du moteur (SVG/HTML/JSON) : Le Modèle DOIT fournir uniquement les données et relations structurées.
  - `moteur` (`Optional[str]`, défaut `None` — **Le Modèle DOIT laisser `None` en cas d'hésitation** pour déléguer le choix optimal, ou cibler l'un des 8 moteurs selon le besoin) :
    - **Widgets & Visualisations Sur Mesure** :
      - `"html"` : Widgets, simulateurs temps réel, schémas d'architecture cliquables, frises chronologiques modernes, plannings Gantt riches, tableaux filtrables et animations pédagogiques Canvas/SVG en HTML5/CSS/JS autonome hors ligne.
    - **Biologie & Chimie Moléculaire** :
      - `"bio"` : Structure macromoléculaire 3D officielle — **CONTRAINTE CRITIQUE** : `donnees_contextuelles` **DOIT** fournir un code officiel **RCSB PDB à 4 caractères** (ex. `4HHB`, `1BNA`) ou **PubChem `CID:<num>`** (ex. `CID:2519`) ; il est **ABSOLUMENT INTERDIT** d'inventer des coordonnées atomiques.
      - `"chem"` : Formule chimique topologique 2D plane (fournir la chaîne SMILES dans `donnees_contextuelles`).
    - **Mathématiques & Sciences** :
      - `"science"` : Graphiques scientifiques, courbes paramétriques 2D/3D, surfaces 3D et distributions (Plotly).
      - `"echarts"` : Tableaux de bord statistiques 2D (barres, lignes, radar, sankey, jauge, graphes de réseau) et graphiques 3D WebGL (ECharts-GL).
    - **Diagrammes & Vectoriel** :
      - `"mermaid"` (organigrammes, séquences, états, classes, ER, incluant croquis `handDrawn` et Gantt), `"markmap"` (carte mentale hiérarchique), `"svg"` (schéma ou illustration vectorielle 2D statique sur mesure). *(Pour toute carte géographique, utiliser exclusivement `search_show_maps` du guide `web_search_and_browsing`.)*

---

## 2. GÉNÉRATION ET RETOUCHE D'IMAGES (`generate_image`, `close_image_session`)
- **Contrainte d'environnement** : Outils strictement réservés au Modèle principal (**ABSOLUMENT INTERDITS depuis un Sous-Agent headless**). La génération s'exécute via le rôle d'imagerie **`MODEL_HEPHAESTUS`** sur le moteur d'images affecté par L'Utilisateur. Si aucun moteur d'images n'est configuré sur `MODEL_HEPHAESTUS`, l'outil échoue immédiatement avec `error_code="model_not_configured"` (ne pas réessayer ; orienter L'Utilisateur vers **Réglages → Préférences → Modèles IA**). Les images produites sont nommées à partir du radical `3..32` caractères ASCII `snake_case` imposé par `filename_no_ext` suivi de l'extension `.png` (la sortie est toujours au format **PNG**, avec conversion automatique en mémoire si l'API renvoie un autre format). Le contrôle qualité multimodal automatique est activable via `review=True` (`False` par défaut). Les rendus sont versionnés à chaque essai/retouche dans le workspace `generated` du Codex (`generated/<filename_no_ext>.png`, `resource_type="generated"`), et affichés à L'Utilisateur dans l'Iframe.
- **Guidage UI** : L'Utilisateur peut retrouver, parcourir les versions et exporter ses images générées dans **`Codex & Fichiers → Generated [LECTURE SEULE]`** (bouton **`Exporter (.zip)`**).
- **Spécifications des Paramètres de `generate_image`** :
  - `prompt` (`str`, requis) : Description exhaustive de l'image à produire (sujet, cadrage, style artistique, éclairage, palette, texte éventuel) ou instructions chirurgicales de correction/retouche lors de la reprise d'un `sub_sid`. Rédiger selon le protocole **PCI** (formalisme univoque à haut ratio signal/bruit, factuel, impératif).
  - `filename_no_ext` (`str`, requis) : Le Modèle DOIT fournir un radical descriptif sans extension (`3..32` caractères ASCII `snake_case` après normalisation ; extension `.png` ajoutée automatiquement). Figé à la création ; ignoré en retouche (`sub_sid`).
  - `aspect_ratio` (`Literal["1:1", "3:4", "4:3", "9:16", "16:9", "3:2", "2:3", "5:4", "4:5", "21:9", "4:1", "1:4", "8:1", "1:8"]`, défaut `"1:1"`) : Ratio géométrique cible parmi les 14 ratios supportés (`"1:1"` carré, `"4:3"` / `"16:9"` / `"3:2"` / `"5:4"` / `"21:9"` / `"4:1"` / `"8:1"` paysage, `"3:4"` / `"9:16"` / `"2:3"` / `"4:5"` / `"1:4"` / `"1:8"` portrait).
  - `image_size` (`Literal["1K", "2K", "4K", "8K"]`, défaut `"1K"`) : Le Modèle DOIT rester en `"1K"` sauf besoin explicite (impression, grand format, détails fins).
  - `background` (`Literal["auto", "opaque", "transparent"]`, défaut `"auto"`) : `"transparent"` pour logos, icônes, stickers ou détourages (PNG RGBA natif).
  - **Comportement multi-moteurs sur `MODEL_HEPHAESTUS`** : les 14 ratios exacts, `1K..8K` et `background="transparent"` s'appliquent intégralement sur les 3 moteurs Gemini (`Gemini Code Assist`, `AI Studio`, `Vertex AI`) ; sur `OpenAI Compatible`, le ratio est quantifié en `1024x1024` / `1536x1024` / `1024x1536` (`image_size` et `background` ignorés) ; sur `Ollama`, les dimensions sont arrondies en multiples de `64` (`background` ignoré).
  - `input_images` (`Optional[List[str]]`, défaut `None`, maximum `10` images) : Cible(s) optionnelle(s) d'une ou plusieurs images de référence (fusion de visuels, composition de sujets/décors, transfert de style, retouche multi-sources) : IDs Registre (`DOC_...`, `U_...`, `dlg_img_...`), chemins/noms dans le Codex ou l'Espace Personnel (`main/...`, `generated/...`, `sandbox/...`, `plans/...`, `files/...`, `browserviews/...`), URNs Codex (`codex:current:...`), ou URLs publiques (`http(s)://`). **Refus strict des fichiers SVG** (formats matriciels uniquement : PNG, JPEG, WEBP, HEIC et HEIF transmis directement ; tout autre format raster tel que GIF est converti automatiquement en PNG en mémoire). Accepte une image unique (ex: `["main/perso.png"]`) ou plusieurs images (ex: `["main/perso.png", "files/decor.jpg", "generated/style.png"]`).
    - **Règle d'Isolation Base64** : Il est ABSOLUMENT INTERDIT pour Le Modèle de lire ou d'encoder lui-même l'image en Base64 ; `generate_image` charge directement la cible en interne.
  - `review` (`bool`, défaut `False`) : Le Modèle DOIT activer `review=True` dès que la demande comporte des contraintes vérifiables objectivement (exactitude binaire : conforme / non conforme) dont l'écart pourrait échapper à un examen rapide par L'Utilisateur ; pour toute demande d'appréciation esthétique ou stylistique, `review=False`.
  - `sub_sid` (`Optional[str]`, défaut `None`) :
    - **Création initiale** : Omettre (`None`) pour ouvrir une nouvelle session `dlg_img_xxxxxxxx`.
    - **Retouche itérative** : Fournir obligatoirement le `sub_sid` retourné au tour précédent pour poursuivre dans le même fil multimodal (chaque retouche est commitée comme une nouvelle révision Git du même fichier dans `generated/`). La retouche réutilise le moteur/instance d'origine avec repli automatique sur l'affectation `MODEL_HEPHAESTUS` active si cette instance n'est plus disponible.
- **Protocole Impératif de Restitution et Cycle de Vie Session (`close_image_session`)** :
  1. **Interdiction de Redondance Markdown** : L'affichage étant assuré par l'Iframe, il est **ABSOLUMENT INTERDIT** pour Le Modèle d'émettre une balise Markdown `![...](...)` dans sa réponse. Le Modèle DOIT uniquement mentionner l'URN Codex navigable (`[nom_fichier.png](codex:current:generated/nom_fichier.png)`).
  2. **Vérification auprès de L'Utilisateur** : Le Modèle principal ne voyant pas l'image binaire, il **DOIT IMPÉRATIVEMENT** s'assurer auprès de L'Utilisateur que l'image générée lui convient ou s'il souhaite la retoucher.
  3. **Fermeture et Relance de la Session (`close_image_session(sub_sid)`)** :
     - Si L'Utilisateur demande une modification ou retouche : Le Modèle DOIT rappeler `generate_image(prompt="...", filename_no_ext="nom_fichier", sub_sid="dlg_img_...")` (avec `aspect_ratio`, `image_size`, `background`, `review` ou `input_images` si pertinent ; `filename_no_ext` est ignoré en retouche).
     - Si L'Utilisateur demande de recommencer depuis le début (*from scratch*) : Le Modèle DOIT appeler `close_image_session(sub_sid="dlg_img_...")` puis `generate_image(prompt="...", filename_no_ext="nom_fichier", sub_sid=None)`.
     - Dès que L'Utilisateur confirme que l'image lui convient : Le Modèle DOIT appeler **`close_image_session(sub_sid="dlg_img_...")`** pour basculer la session en archive lecture seule (`status="purged"`, rétention `1440` min / 24h avant purge automatique, non réutilisable pour retouche) tout en conservant définitivement l'image dans `codex/generated/`.

---

## 3. SURVEILLANCE DE LA SATURATION DU CONTEXTE (`get_context_load`)
- **Contrainte d'environnement** : **Réservé au Modèle principal — ABSOLUMENT INTERDIT depuis un Sous-Agent headless**.
- Retourne un objet JSON contenant `context_load_percent`, `used_tokens` (entier), `total_limit`, `status` (`"SAFE"` $\le 40\%$, `"WARNING"` $> 40\%$, `"CRITICAL"` $> 60\%$) et `details: {"prompt": ..., "candidates": ...}`. Au 1er tour d'un chat neuf ou sur une conversation temporaire non sauvegardée, aucune métrique n'est encore enregistrée (`status="warning"`).
- **Compaction Automatique, Manuelle (`/compact`), Fenêtre Dynamique & Escalade Cognitive** : `get_context_load` calcule `context_load_percent` et `status` (`"SAFE"` $\le 40\%$, `"WARNING"` $> 40\%$, `"CRITICAL"` $> 60\%$) par rapport à `total_limit` configuré en Valve (`1 048 576` par défaut), alors que la jauge UI, la compaction (`> 60 %` auto, `> 20 %` `/compact`, cible `20 %` du budget utile, hors conversation temporaire et Canal) et le refus pré-vol strict (`99 %`, hors Canal où l'élagage glissant s'applique avant refus) reposent sur la **fenêtre dynamique `max_input_tokens` du modèle actif**. Ainsi, `status="CRITICAL"` (`> 60%`) sur `get_context_load` ne coïncide pas systématiquement avec le déclenchement de la compaction ; sur un modèle à fenêtre plus petite que `1M`, Le Modèle DOIT comparer `used_tokens` à la fenêtre effective du modèle actif plutôt que se fier au statut `"SAFE"` calculé sur `1M`. Si la charge devient critique, Le Modèle PEUT mobiliser `MODEL_PROMETHEUS` ou `MODEL_ATHENA` (sous réserve de disponibilité et de capacité contextuelle du palier cible) et DOIT déléguer les opérations lourdes aux Sous-Agents (`delegate_to_agent`) pour préserver la fenêtre d'attention.
- **Guidage UI** : L'Utilisateur peut consulter ses jetons consommés, son moteur actif et ses métriques de quotas ou de consommation par un **clic sur la jauge de contexte** en bas du chat, ou forcer leur rafraîchissement immédiat par un **double-clic**.
