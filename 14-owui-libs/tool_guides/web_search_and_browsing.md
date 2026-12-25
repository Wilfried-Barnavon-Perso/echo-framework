---
domain_id: web_search_and_browsing
version: 6.55.7.1
updated_at: 2026-12-21
name: Recherche Web Souveraine, Navigateur Autonome & Géolocalisation Maps
description: Escalade de recherche Web (Réponses instantanées, Méta-moteur de recherche, Deep Research), navigation interactive via le Navigateur Autonome et ancrage cartographique Maps.
tools: [search_instant_answer, search_web, delegate_deep_research, delegate_web_browsing, analyze_web_page, archive_web_page, web_browse_reset, get_browser_frames_history, retain_browser_frame, open_browser_ui, search_show_maps]
keywords: [web, search, recherche, searxng, engines, moteurs, browser, navigateur, browserview, browserviews, capture, screenshot, frame, clip, mp4, http_status, url, page, maps, map, carte, geolocation, géolocalisation, deep_research, sub_sid, cohort_id, allowed_tools, news, actualité, science, scholar, arxiv, pubmed, openalex, cve, nvd, huggingface, cinema, cinéma, movies, imdb, senscritique, weather, météo, books, livres, annas]
quickstarts:
  delegate_web_browsing: delegate_web_browsing(task_objective, start_url=None, ...) — navigation Playwright interactive.
  archive_web_page: archive_web_page(url) — indexe la page en RAG de session.
  web_browse_reset: web_browse_reset() — réinitialise la session Playwright.
  get_browser_frames_history: get_browser_frames_history(depth=10) — liste les captures de navigation.
  retain_browser_frame: retain_browser_frame(file_id, retain=True) — épingle ou libère une capture.
  open_browser_ui: open_browser_ui(frame_index=None) — ouvre l'onglet Navigateur Web.
  search_show_maps: search_show_maps(query, origin, destination, travel_mode, avoid, route_preference, waypoints, ...) — lieux, itinéraires (évitements, critère, max 10 étapes), transports et cartes interactives.
---

# MANUEL OPÉRATIONNEL : RECHERCHE WEB, NAVIGATEUR AUTONOME & MAPS (`web_search_and_browsing`)

## 1. HIÉRARCHIE D'ESCALADE DE L'INVESTIGATION WEB

1. **Niveau 1 — Définition / Fait Encyclopédique Statique (`search_instant_answer(query)`)** :
   - `query: str` (**REQUIS**). Interroge le moteur de réponses instantanées pour des définitions de concepts, biographies ou dates établies (**proscrit pour l'actualité**).
   - **Enchaînement** : Si `status="no_result"`, Le Modèle DOIT basculer sur `search_web`.
2. **Niveau 2 — Recherche Web Rapide par Extraits (`search_web(query, categories=None, time_range=None, language=None, safesearch=1, engines=None)`)** :
   - `query: str` (**REQUIS**). Interroge le Méta-moteur de recherche et retourne jusqu'à 8 extraits courts (snippets), URLs ainsi que les blocs structurés `answers` et `infoboxes` lorsqu'ils sont disponibles.
   - `categories` : `'general'`, `'it'`, `'science'`, `'images'`, `'videos'`, `'social media'`, `'news'`, `'music'`, `'map'`, `'files'`, `'movies'`, `'weather'`.
   - `time_range` : `'day'`, `'week'`, `'month'`, `'year'`. Le Modèle **DOIT TOUJOURS** renseigner `time_range` dès que la requête porte sur l'actualité ou des faits récents.
   - `language` : `'fr-FR'`, `'en-US'`, `'es-ES'`, `'de-DE'`, `'it-IT'`, `'pt-PT'`, `'all'` ou `None` (défaut dynamique aligné sur la locale Utilisateur) ; `safesearch` : `1` (défaut) ; `engines` : moteurs cibles optionnels séparés par des virgules.
   - **RÈGLE ANTI-SPAM** : Il est **ABSOLUMENT INTERDIT** d'exécuter plus de 2 appels simultanés à `search_web` dans un même tour.
   - **Vérification du contenu complet** : Si les extraits sont insuffisants ou nécessitent lecture intégrale d'une URL identifiée, Le Modèle DOIT utiliser `analyze_web_page(url, query)` ou `delegate_deep_research`.
3. **Niveau 3 — Recherche Profonde Multi-Sources (`delegate_deep_research(query, engines=None, target_model_key="MODEL_PROMETHEUS:medium", sub_sid=None, cohort_id=None, allowed_tools=None)`)** :
   - **Contrainte d'environnement** : Autorisé pour l'Orchestrateur principal et les supérieurs hiérarchiques `can_delegate=True` (`Stratège` / `Capitaine`, `depth < 3`). **ABSOLUMENT INTERDIT** depuis un `Hoplite` feuille (`can_delegate=False`).
   - `query: str` (**REQUIS**). Délègue une investigation complexe à un Sous-Agent autonome multi-tours (`target_model_key` au format `MODEL_*:level`, défaut `"MODEL_PROMETHEUS:medium"` — consulter `tool_advisor` / `agent_orchestration` pour le choix `modèle:thinking_level` ; `engines` optionnel ex: `'google scholar,semantic scholar,wikipedia'` ; passe autonome bornée à **15 tours d'outils / 300s**) qui croise les requêtes, ouvre les pages via le Navigateur Autonome et synthétise un rapport sourcé.
   - `sub_sid` (`Optional[str]`, défaut `None`) : Identifiant explicite optionnel pour la session `thread_deepresearch_<hex8>` ou sa reprise. Une session terminée se clôt via `control_subagents(action="close", target_ids=[sub_sid])`.
   - `cohort_id` (`Optional[str]`, défaut `None`) : Identifiant passé **sans préfixe `phx_`** (caractères non alphanumériques hors `-_` retirés (ASCII `[a-zA-Z0-9_-]` recommandé), **`_` convertis en `-`**, repli `"cohort"` → `phx_<id>` ; un préfixe `phx_` fourni à tort deviendrait `phx_phx-...`) rattachant la session à une Cohorte légère lorsqu'elle est invoquée hors d'un groupe hiérarchique parent.
   - `allowed_tools` (`Optional[List[str]]`, défaut `None`) : Surcharge ou patch (`["*"]`, `["+outil", "-outil"]`, liste explicite) appliqué à la liste par défaut (`search_web`, `search_instant_answer`, `search_show_maps`, `wait_timer`, `delegate_web_browsing`).
4. **Niveau 4 — Interaction Web Complexe (`delegate_web_browsing`)** :
   - **Contrainte d'environnement** : Autorisé pour l'Orchestrateur principal, les supérieurs hiérarchiques `can_delegate=True` (`Stratège` / `Capitaine`, `depth < 3`) et les Sous-Agents disposant de l'outil dans leur pool (`allowed_tools`).
   - **INTERDICTION FORMELLE (Recherche généraliste)** : Il est **ABSOLUMENT INTERDIT** d'utiliser `delegate_web_browsing` pour lancer une recherche généraliste sur Google, Bing ou DuckDuckGo. Le Modèle **DOIT** toujours trouver d'abord l'URL cible via `search_web`, utiliser `analyze_web_page` pour lire une page statique, et réserver `delegate_web_browsing` exclusivement aux pages exigeant une interaction DOM/JS, des clics, une pagination dynamique ou des formulaires.

### 1.1 Référentiel des identifiants exacts `engines` (par catégorie)
Lorsque `categories` suffit, omettre `engines` pour interroger tout le pool actif de la catégorie. Pour cibler un sous-ensemble via `engines` (séparés par des virgules, espaces internes conservés) :
- `general` : `google`, `google cse`, `bing`, `duckduckgo`, `qwant`, `yahoo`, `yep`, `mwmbl`, `crowdview`, `wikipedia`, `wikidata`, `wolframalpha`, `ddg definitions`, `encyclosearch`, `wikibooks`, `wikisource`, `wikiquote`, `wikiversity`, `wikivoyage`, `wikispecies`, `currency`.
- `it` : `github`, `gitlab`, `codeberg`, `bitbucket`, `sourcehut`, `gitea.com`, `stackoverflow`, `superuser`, `askubuntu`, `discuss.python`, `hackernews`, `lobste.rs`, `mdn`, `microsoft learn`, `huggingface`, `huggingface datasets`, `huggingface spaces`, `ollama`, `pypi`, `npm`, `crates.io`, `lib.rs`, `pkg.go.dev`, `nuget`, `packagist`, `rubygems`, `docker hub`, `national vulnerability database`, `arch linux wiki`, `gentoo`, `nixos wiki`, `alpine linux packages`, `hoogle`, `mankier`, `fdroid`, `apk mirror`, `apple app store`, `google play apps`.
- `science` : `arxiv`, `pubmed`, `google scholar`, `semantic scholar`, `openalex`, `crossref`, `europepmc`, `openairedatasets`, `openairepublications`, `pdbe`, `wikispecies`.
- `news` : `google news`, `bing news`, `duckduckgo news`, `qwant news`, `brave.news`, `reuters`, `wikinews`, `tagesschau`, `ansa`, `il post`, `tusksearch news`, `fireball news`, `naver news`.
- `images` : `google images`, `bing images`, `duckduckgo images`, `qwant images`, `brave.images`, `google cse images`, `openverse`, `pixabay images`, `artic`, `pinterest`, `wikicommons.images`, `unsplash`, `pexels`, `500px`, `picjumbo`, `stocksnap`, `shopify stock`, `1x`.
- `videos` : `youtube`, `google videos`, `bing videos`, `duckduckgo videos`, `qwant videos`, `brave.videos`, `dailymotion`, `vimeo`, `ina`, `media.ccc.de`, `pixabay videos`, `odysee`, `sepiasearch`, `wikicommons.videos`.
- `social media` : `lemmy posts`, `lemmy communities`, `lemmy comments`, `lemmy users`, `mastodon users`, `mastodon hashtags`, `tootfinder` *(pour Reddit / X, utiliser `general` avec `site:reddit.com` ou `site:x.com`)*.
- `music` : `youtube`, `deezer`, `soundcloud`, `bandcamp`, `genius`, `mixcloud`, `radio browser`, `wikicommons.audio`.
- `files` : `annas archive`, `findfiles`, `wikicommons.files`.
- `map` : `openstreetmap`, `photon`, `apple maps`.
- `movies` : `imdb`, `tmdb`, `rottentomatoes`, `senscritique`.
- `weather` : `wttr.in`, `openmeteo`.

---

## 2. LE NAVIGATEUR AUTONOME

### 2.1 Lecture Sémantique & Archivage Direct d'une URL
- `analyze_web_page(url, query)` (**À PRIVILÉGIER sur une URL connue**) :
  - Ouvre `url`, extrait l'intégralité du texte de la page et délègue son analyse à un Sous-Agent (`MODEL_APOLLO`) pour répondre précisément à la directive `query` sans saturer la Mémoire Vectorielle de la session.
- `archive_web_page(url)` :
  - Extrait le texte intégral d'une page web volumineuse, l'écrit dans `{domain}_{hex6}_archive.md` et l'enregistre au statut `pending_ingestion` (vectorisé automatiquement dans la **Mémoire Vectorielle de la session** au tour suivant, interrogeable via `search_sessions_context`).

### 2.2 Navigation Interactive Multi-Étapes (`delegate_web_browsing`)
- **Concurrence globale** : Maximum **`2` sessions `delegate_web_browsing` simultanées**.
- **Téléchargements automatiques** : Tout fichier téléchargé durant une session `delegate_web_browsing` est automatiquement ingéré dans la conversation courante (vérifiable immédiatement via `query_registry`).
- `task_objective` : Mission complète confiée au Navigateur Autonome (DOIT inclure le contexte général et spatio-temporel utile).
- `start_url` : URL initiale optionnelle.
- `sub_sid` : Identifiant de session de navigation optionnel (`thread_web_*`). Permet de reprendre une navigation existante après un point de contrôle (`status="suspended_checkpoint"` au bout de **8 tours d'actions / 120s**) soit en rappelant `delegate_web_browsing(task_objective=..., sub_sid=...)`, soit via `control_subagents(action="resume", target_ids=[sub_sid])`. Les métadonnées de retour incluent la télémétrie HTTP (`final_url`, `http_status`, `http_status_text`, `navigation_statuses`), et Le Sous-Agent est informé des codes HTTP `>= 400`.
- `cohort_id` (`Optional[str]`, défaut `None`) : Identifiant passé **sans préfixe `phx_`** (caractères non alphanumériques hors `-_` retirés (ASCII `[a-zA-Z0-9_-]` recommandé), **`_` convertis en `-`**, repli `"cohort"` → `phx_<id>` ; un préfixe `phx_` fourni à tort deviendrait `phx_phx-...`) rattachant la session de navigation à une Cohorte légère lorsqu'elle est invoquée hors d'un groupe hiérarchique parent.
- `target_model_key` : `"MODEL_ZEPHYR"`, `"MODEL_APOLLO"` (défaut), `"MODEL_PROMETHEUS"` ou `"MODEL_ATHENA"` — attend un **modèle nu** sans suffixe `:level` (l'effort est piloté automatiquement tour par tour : `low` en navigation, `high` en inspection/synthèse).
- **Administration du Navigateur Autonome** :
  - `get_browser_frames_history(depth=10)` : Opère en **lecture seule non destructive** et restitue l'historique des dernières captures d'écran présentes sur disque (`file_id`, `date`, `frame`, `session_id`, `url`, `http_status`, `action`, `status`, `retained`, et `has_clip` indiquant la présence d'un clip vidéo MP4 d'action rejouable et téléchargeable dans l'onglet **`Navigateur Web`**).
  - `retain_browser_frame(file_id, retain=True)` : Marque une capture de navigation (`resource_type="browserview"`, stockée dans `browserviews/`) au statut `"retained"` pour la préserver (ainsi que son clip vidéo MP4 d'action) de la purge automatique en fin de session (ou la repasse en `"transient"` si `retain=False`). Les clips `"transient"` sont soumis à un plafond FIFO par conversation (`50 clips / 60 Mo`, sans supprimer les captures HD), les captures `"transient"` bénéficient d'un délai de grâce de **`1800s` (30 min)** avant purge en fin de session navigateur (`web_browse_reset` / `control_subagents(action="close", target_ids=[sub_sid])` / expiration), et le clonage/migration de session ne transfère que les captures `"retained"`.
  - `open_browser_ui(frame_index=None)` : Ouvre l'onglet natif **`Navigateur Web`** dans l'interface de L'Utilisateur avec suivi temps réel continu (ou positionné sur l'index de capture indiqué). **ABSOLUMENT INTERDIT** depuis un Sous-Agent headless.
  - `web_browse_reset()` : Réinitialise immédiatement la session active du Navigateur Autonome.
  - Fermeture et purge d'une session `thread_web_*` : Le Modèle DOIT appeler **`control_subagents(action="close", target_ids=[sub_sid])`**.
- **Guidage UI** : L'Utilisateur suit la navigation en direct dans l'onglet **`Navigateur Web`** (**`🔴 EN DIRECT`** / **`⏸️ DIFFÉRÉ`**, bascule **`🎬 Voir l'action`** / **`🖼️ Image HD`**, **`🎬 Clips`**, épinglage **`📌 Conserver`** contre la purge de 30 min, et **`✂️ Recadrer`** pour copier ou exporter une zone en PNG) et peut basculer le profil `desktop`/`mobile` via **`+` → `Outils` → icône `Vannes`** d'**`ECHO - Moteur de navigation`** (clic `Par défaut` → `Sur mesure` → `Enregistrer`).

---

## 3. GÉOLOCALISATION & AFFICHAGE DE CARTES (`search_show_maps`)
- `search_show_maps(query=None, latitude=None, longitude=None, origin=None, destination=None, travel_mode="driving", avoid=None, route_preference="fastest", waypoints=None, markers=None, polylines=None, title=None, print_map=True)` :
  - Outil cartographique unifié et souverain (sans dépendance LLM ni capacité `native_maps` / Google Maps Grounding), couvrant 3 modes :
    1. **Recherche Lieu / POI (`query`)** : Interroge SearXNG (`categories="map"` : `openstreetmap`, `photon`, `apple maps`) avec fallback Photon puis Nominatim, trie par distance Haversine lorsque `latitude` et `longitude` sont fournies et enrichit optionnellement les fiches par requête groupée Overpass via ID OSM (`opening_hours`, `phone`, `website`, `cuisine`, `wheelchair`). Affichage par défaut en **Google Maps Embed sans clé** (`output=embed` + puces lieux, ou MapLibre + OpenFreeMap via la UserValve `MAP_RENDERER="maplibre"`). Compléter via `search_web` pour les avis utilisateurs ou horaires exceptionnels.
    2. **Itinéraire (`origin`, `destination`, `travel_mode`, `avoid`, `route_preference`, `waypoints`)** : `travel_mode` parmi `"driving"` (défaut), `"walking"`, `"bicycling"`, `"transit"`. Géocode départ, étapes éventuelles et arrivée en parallèle (coordonnées directes, SearXNG `map`, Photon, Nominatim), puis utilise Valhalla public (support multi-legs et `alternates=2` hors étapes) avec fallback OSRM (`steps=true`) pour `driving`/`walking`/`bicycling`, ou Transitous/MOTIS (fallback tracé pointillé + lien externe si hors couverture ou indisponible) pour `transit`. Options d'itinéraire :
       - `avoid` (`Optional[List[Literal["tolls", "highways", "ferries"]]]`) : exclusions actives sur `"driving"` (ex : `avoid=["highways", "tolls"]` pour privilégier le réseau secondaire / sans péage). En `"walking"`/`"bicycling"`, seul `"ferries"` est retenu ; intégralement ignoré en `"transit"` (avec note informative). Le fallback OSRM public peut rejeter certaines exclusions en HTTP 400 : l'outil se replie alors automatiquement (`exclude` partiel puis sans `exclude`) en exposant `avoid_applied=False` et un avertissement explicite.
       - `route_preference` (`"fastest"` par défaut ou `"shortest"`) : trie les trajets candidats par durée minimale ou distance minimale (et active `shortest: True` côté Valhalla).
       - `waypoints` (`Optional[List[str]]`, max `10` étapes) : étapes intermédiaires géocodées dans l'ordre strict (erreur `invalid_arguments` au-delà de 10), tracées avec marqueurs ambre (`#f59e0b`) en MapLibre et transmises via `+to:` dans Google Maps Embed ; ignorées en `"transit"` (avec note informative). Le lien externe Google Maps `api=1` est plafonné à `9` étapes (limite desktop officielle) avec note explicative si dépassé.
       - **Alignement & alternatives** : en l'absence de `waypoints` explicites, des points de passage sont échantillonnés automatiquement par **distance cumulée Haversine** pour aligner Google Maps Embed (`+to:`) sur Valhalla/OSRM. Jusqu'à 2 `alternatives` compactes distinctes (`distance_km`, `duration_min`) sont exposées dans le statut et le résumé texte.
       - Affichage par défaut en **Google Maps Embed sans clé** (`saddr`/`daddr`/`dirflg`), ou tracé vectoriel MapLibre + OpenFreeMap (départ vert, étapes/correspondances ambre, arrivée rouge, marche en pointillés gris, transport en bleu) via la UserValve `MAP_RENDERER="maplibre"`.
    3. **Carte personnalisée (`markers` / `polylines`)** : Trace directement sur carte vectorielle MapLibre + OpenFreeMap des marqueurs (`[{lat, lng, label?, popup?, color?}]`) et/ou polylignes (`[{points: [[lat, lng], ...], label?, color?, dashed?}]`) à partir de coordonnées GPS connues, avec bouton d'ouverture externe.
  - **Contrainte Sous-Agent Headless** : Tout Sous-Agent headless appelant `search_show_maps` **DOIT IMPÉRATIVEMENT** passer `print_map=False`.
  - `latitude` / `longitude` : Coordonnées décimales optionnelles (issues de `<artifact id="AEC_localisation">`) pour centrer la recherche ou la carte. Elles **DOIVENT** être fournies conjointement (les deux ou aucune).
