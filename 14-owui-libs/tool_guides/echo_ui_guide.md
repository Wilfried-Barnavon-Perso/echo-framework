---
domain_id: echo_ui_guide
version: 6.43.7.1
updated_at: 2026-12-10
name: Guide de l'Interface Utilisateur ECHO-UI (Navigation, Canaux, Vannes, Onglets & Réglages)
description: Parcours pas-à-pas dans l'interface ECHO-UI (barre latérale, canaux multi-utilisateurs, Vannes, filtres, commandes slash, onglets latéraux, Espace de travail, Coffre, Réglages et Authentification LLM) pour guider directement L'Utilisateur.
tools: []
keywords: [interface, ui, user_interface, interface_utilisateur, echo-ui, user_help, aide_utilisateur, where_to_click, ou_cliquer, barre_laterale, sidebar, user_menu, menu_utilisateur, canaux, channels, private_drawer, tiroir_prive, chuchotement, whisper, workspace, espace_de_travail, tab, onglet, right_panel, panneau_droit, split_view, admin_panel, panneau_administration, reglages, parametres, settings, vannes, valves, default, par_defaut, custom, sur_mesure, share_name, partager_mon_nom, override_location, surcharger_ma_position, shortcut, raccourci, slash, voice_mode, mode_vocal, voice_call, appel_vocal, dictation, dictee, temporary_chat, conversation_temporaire, continue_chat, poursuivre, archives, archived_chats, conversations_archivees, terminal, local_terminal, terminal_local, ssh_terminal, terminal_ssh, desktop, bureau_distant, remote_desktop, api_priority, schedule_automation, planifier_automatisation, automations, automatisations, llm_auth, authentification_llm, oauth2, ai_studio, grammatical_gender, genre_grammatical, echo_icon, icone_echo, notifications, webhooks, read_only, lecture_seule, allowed_agent, agent_autorise, export_zip, exporter_zip]
---

# MANUEL OPÉRATIONNEL : GUIDAGE UTILISATEUR ECHO-UI (`echo_ui_guide`)

## 1. RÈGLE D'EXPLOITATION POUR LE MODÈLE
- Lorsque L'Utilisateur demande où cliquer, comment configurer un réglage, déverrouiller un terminal, ajouter un secret ou utiliser une commande dans ECHO-UI, Le Modèle **DOIT** fournir le chemin exact pas-à-pas (`Menu → Onglet → Bouton`) avec les intitulés affichés à l'écran.
- Lorsqu'un outil requiert une action humaine préalable ou complémentaire (déverrouillage d'un terminal SSH, ajout d'un secret dans le Coffre, connexion dans **Authentification LLM**, ajustement d'une **Vanne**), Le Modèle **DOIT** indiquer immédiatement la procédure exacte à suivre.
- Il est **ABSOLUMENT INTERDIT** d'exposer des noms de briques internes, de fichiers sources, de routes techniques ou d'identifiants de variables.

---

## 2. BARRE LATÉRALE GAUCHE & MENU UTILISATEUR
- **En-tête & Actions principales** :
  - Icône **Notifications** / **`Inbox`** : onglets **`Tout`** et **`Non lu`**, suppression unitaire par entrée et bouton **`Tout effacer`**.
  - Boutons **`Nouvelle conversation`** et **`Recherche`** dans l'historique.
- **Accès rapides épinglés (haut de barre latérale)** :
  - **`Espace de travail`** est épinglé par défaut.
  - **`Calendrier`** et **`Automatisations`** peuvent être épinglés ou désépinglés depuis le menu utilisateur par **`Shift` + clic**.
- **Dossiers & Conversations privées** :
  - Classement par dossiers (glisser-déposer d'une conversation dans un dossier) et par étiquettes ; import rapide d'une conversation en glissant-déposant un fichier `.json` dans la barre latérale.
  - Menu contextuel **`...`** d'une conversation en barre latérale : **`Partager`**, **`Télécharger`** (`.json`, `.txt`, `.pdf`), **`Renommer`**, **`Épingler`** / **`Désépingler`**, **`Dupliquer la conversation`**, **`Déplacer`**, **`Archiver`**, **`Choisir`** (sélection multiple pour export ou suppression groupée), **`Supprimer`** *(astuce : maintenir `Maj` au survol affiche directement l'icône corbeille)*.
- **Menu profil (tout en bas à gauche)** :
  - **`<Nom de l'utilisateur>`** (ouvre **`Réglages → Compte`**), **`Espace de travail`**, **`Calendrier`**, **`Automatisations`**, **`Clavier`** (ouvre **`Réglages → Raccourcis`**), **`Panneau d'administration`** (administrateurs uniquement), **`Réglages`**, badge **`Utilisateurs connectés`**, **`Déconnexion`**.
  - *Raccourcis clavier* : consultables dans **`Réglages → Raccourcis`**.

---

## 3. CANAUX MULTI-UTILISATEURS (`Écho #0` vs `Mon Écho #k`)
- **Créer, Rejoindre & Gérer un Canal** :
  - **Créer** : section **`Canaux`** (barre latérale gauche) → **`+`** (`Nouveau Canal ECHO`) : renseigner le nom, choisir la posture initiale d'**`Écho #0`** et inviter jusqu'à **8 participants**.
  - **Rejoindre** : sur une invitation reçue en barre latérale, cliquer sur **`✅ Accepter`** ou **`❌ Refuser`**.
  - **Indicateurs en barre latérale** : pastille verte pulsante (`Vous avez été cité`, mention non lue), pastille bleue (`Nouveau message`), badge **`✨`** lorsque le Partenaire personnel est en veille.
  - **Menu `...` d'un canal (barre latérale)** : **`Télécharger`** (`.json`, `.txt`, `.pdf`), **`Copier`**, **`Imprimer`**, **`Renommer`** (Maître uniquement), **`Quitter le canal`** (membre) ou **`Supprimer le canal`** (Maître uniquement) ; **menu `...` en en-tête de canal** : **`Retour en haut`**, **`Aperçu`**, et pour le **Maître** uniquement **`Planifier une automatisation`** (destination **`Canal`** dans **`Automatisations`**, avec lien **`Voir le canal`** ou état **`Canal cible supprimé`**).
- **`Écho #0` (IA publique du salon)** :
  - Accessible via le bouton **`Écho #0`** en haut à droite du canal (badge **`@ Appel`** ou **`👂 Autonome`**).
  - Seul le **Maître** peut modifier sa posture — **`@ Sur appel`** (répond uniquement sur mention `@Écho #0`, recommandé) ou **`👂 Autonome`** (intervient spontanément sur blocage, erreur ou demande outillée) — et gérer les membres (**`+ Inviter`** / **`Retirer`**).
  - `Écho #0` n'accède ni à la mémoire personnelle, ni aux secrets du Coffre, ni aux autres conversations des membres ; son routage cognitif hérite des **Vannes** personnelles du Maître.
- **`Mon Écho #k` (Partenaire privé personnel, invisible aux autres membres)** :
  - **Bascule de veille (haut à droite)** : cliquer sur **`⚪ Sur demande · Mon Écho #k`** / **`👂 Veille · Mon Écho #k`** pour alterner en 1 clic entre le mode silencieux (`Sur demande`) et l'écoute active (`Veille`, émettant des chuchotements privés).
  - **Dialogue en aparté** : cliquer sur **`✨ Tiroir privé Écho #k`** (au-dessus de la zone de saisie) pour échanger en privé avec son Écho personnel (lecture seule de ses propres Mémoire, Skills et conversations) ou cliquer sur **`✍️ Réponds pour moi`** (avec consigne optionnelle) afin de générer une proposition de réponse.
  - **Actions sur un chuchotement actif** : **`✅ Oui (Publier)`** publie la réponse dans le salon, **`✏️ Ajuster`** ouvre l'édition du brouillon (**`✏️ Aperçu`** prévisualise), **`❌ Non`** écarte la proposition, et **`💬 Répondre à Écho #k...`** ouvre le tiroir privé.
- **Saisie en canal** : `@` mentionne `@Écho #0` ou un participant ; l'**Appel vocal**, `Dupliquer la conversation`, `Conversation temporaire` et `Poursuivre dans un nouveau chat` sont désactivés dans les Canaux.

---

## 4. BARRE SUPÉRIEURE, ZONE DE SAISIE, `VANNES`, FILTRES & COMMANDES `/`
- **En-tête de conversation** :
  - **Bureau** : la conversation réside dans la barre d'onglets supérieure avec son menu **`...`** (**`Planifier une automatisation`**, **`Partager`**, **`Télécharger`**, **`Dupliquer la conversation`**, **`Poursuivre dans un nouveau chat`** — migre un résumé distillé, les fichiers et la mémoire vers un fil neuf léger —, **`Déplacer`**, **`Archiver`**, gestion des étiquettes, **`Commentaires`** si activé par l'administrateur), le bouton **`+`** d'ouverture d'onglets et l'icône **`Split screen`** tout à droite.
  - **Mobile** : bouton **`Tabs`** en haut à droite.
  - Sur une conversation neuve vide : bouton **`conversation temporaire`** (et icône d'enregistrement pour la sauvegarder). En cours d'activité, la barre supérieure affiche également l'indicateur **`Sous-agents`** et le compte à rebours d'un minuteur d'attente actif.
- **Règle d'or des modales `Vannes`** :
  - Tout paramètre laissé au réglage d'usine affiche le libellé **`Par défaut`** sur sa droite. **Pour le modifier, L'Utilisateur DOIT cliquer sur `Par défaut` (qui bascule en `Sur mesure`) afin de révéler la liste déroulante ou le champ**, saisir sa valeur, puis cliquer sur **`Enregistrer`**.
- **Bouton `Vannes` (icône curseurs dans la barre de saisie)** :
  - **`Cognitive Mode`** : **`AUTO`** (adaptation dynamique jusqu'au plafond choisi avec repli automatique en cas d'indisponibilité) ou **`MANUAL`** (verrouille le fil principal sur le palier choisi ; les Sous-Agents conservent toujours un repli automatique en cas d'indisponibilité ou de blocage filtre).
  - **`Cognitive Model`** : palier cible (**`Zéphyr`**, **`Apollon`**, **`Prométhée`**, **`Athéna`**), affiché en temps réel à droite de la pilule **`Écho`**.
  - **`Thinking Policy`** : effort de réflexion de l'orchestrateur principal uniquement — **`AUTO`** (défaut : nominal avec Boost Thinking ponctuel à la demande sur le tour courant), **`DEFAULT`** (nominal fixe), **`CUT`** (-1 cran économique fixe), **`BOOST`** (+1 cran fixe) ou **`MAX`** (maximum supporté par le modèle).
  - **`Enable Paid Credits`** : autoriser les crédits Google One AI (OAuth2, désactivé par défaut).
  - **`API Priority`** : **`AUTO`** (défaut : démarre en `FLEX` et escalade automatiquement sur erreur `503` vers `STANDARD` puis `PRIORITY` avant tout repli), **`FLEX`** (hors pic), **`STANDARD`** (normal) ou **`PRIORITY`** (haute priorité).
  - **`Max Cascade Attempts`** : nombre maximal de tentatives de repli par tour (`3..10`, défaut `5`).
  - **`Echo Auto Continue Max`** : nombre maximal de relances automatiques sur réponse tronquée par dépassement du `MAX_OUTPUT` de l'API du Modèle (`1..10`, défaut `2`).
- **Menu `+` de la zone de saisie (Fichiers, Filtres & Vannes d'outils)** :
  - **Pièces jointes** : **`Téléverser des fichiers`** (jusqu'à **4 Go** avec progression en `%` ; glisser-déposer et copier-coller supportés), **`Capture`** (caméra ou capture d'écran), **`Joindre une page web`**.
  - **Partager son nom, surcharger sa position ou piloter l'auto-compaction** : ouvrir **`+`** (ou cliquer sur la pastille du filtre dans la barre de saisie) → cliquer sur l'icône **`Vannes`** de **`ECHO User Native Context Filter`** (**`Enable User Name`** pour partager son nom, **`Override Location`** pour saisir une ville ou adresse) ou de **`ECHO Context Compaction Filter`** (**`Enable Auto Compaction`** au seuil de 60 %).
  - **Régler un module d'outils** : **`+` → `Outils`** → icône **`Vannes`** en face de **`ECHO Agent Orchestration`** (tours par round d'un Conseil), **`ECHO Strategic Planner`** (profondeur des sous-tâches), **`ECHO Navigation Engine`** (mode `desktop`/`mobile` et grille navigateur), **`ECHO Sovereign Web Search`** (nombre de résultats) ou **`ECHO Codex Editor`** (modèle d'édition assistée).
- **Jauge de contexte & Badge `WebGPU`** :
  - Un **clic** sur la jauge de contexte affiche le détail des jetons, l'identité Google active et les quotas Cloud (fenêtres de 5 heures et hebdomadaire) ; un **double-clic** force le rafraîchissement immédiat.
  - Le badge **`WebGPU`** indique l'état du moteur sémantique local.
- **Commandes `/` & Voix** :
  - **Commandes Écho** : `/help` (`/aide`), `/status` (`/statut`), `/plan` (élabore un plan formel sans exécution avant validation), `/goal` (exécution autonome continue par Sous-Agents), `/résumé` (`/resume`), `/rédacteur` (`/redacteur`), `/coach`, `/prof`, `/persona`.
  - **Raccourcis UI & Prompts** : `/temporary`, `/fork` (`/dupliquer`), `/settings` (`/reglages`, `/réglages`), `/comments` (disponible uniquement si activé par l'administrateur), ainsi que les prompts personnels créés dans **`Espace de travail → Prompts`**. (`:nom` ouvre le sélecteur d'émojis ; `@` est actif uniquement en Canal).
  - **Voix** : icône micro (**dictée vocale**) et **`Mode vocal`** (appel mains-libres bidirectionnel avec caméra et partage d'écran, désactivé en Canal).
- **Blocs de code, Compaction & Actions sous chaque message** :
  - Chaque bloc de code propose **`Envoyer au Codex`** (enregistre dans `Main` et ouvre **`Codex & Fichiers`**).
  - Sous chaque message : **`Imprimer / Enregistrer en PDF`** et embranchement/duplication de la conversation depuis ce message.
  - Sur une longue session compactée, un séparateur **`Compaction #N · X tours consolidés`** et le bouton **`Charger les messages précédents`** permettent de réafficher l'historique antérieur à la demande.

---

## 5. ONGLETS DE SESSION (`+` / `Tabs` MOBILE) & SPLIT VIEW
Pour afficher le chat et un outil côte à côte, glisser un onglet vers un bord de l'écran ou cliquer sur **`Split screen`** en haut à droite.
- **`Codex & Fichiers`** :
  - Sélecteur de conversation (**`📍 Session actuelle`** ou consultation en lecture seule d'une autre conversation) et 5 espaces : **`Main`**, **`Plans [RO]`**, **`Generated [RO]`**, **`Sandbox`**, **`Files [RO]`**.
  - Barre supérieure et arborescence : bouton **`ZIP`** / **`Exporter (.zip)`** (`Main`, `Sandbox`, `Generated`), **`Nouveau fichier`**, **`Nouveau dossier`**, **`Renommer`**, **`Supprimer`** (ou **`Détacher de la conversation`** dans **`Files [RO]`**).
  - Édition & Consultation : sauvegarde **`Ctrl+S`** / **`Enregistrer (Commit)`**, bascule **`Code`** / **`👁️ Aperçu`**, actions **`Importer (PC → Codex)`**, **`Exporter / Télécharger (Codex → PC)`**, **`Copier`**, **`Imprimer`**.
  - Édition assistée par IA : prévisualisation **`Diff IA`** / **`Texte complet`**, puis **`✅ Accepter & Commiter`**, **`✏️ Appliquer dans l'éditeur`** ou **`❌ Rejeter`**.
  - Historique des révisions : **`Commits (N)`** et barre chronologique basse (**`◀`** / **`▶`**, **`Revenir au présent`**, **`Restaurer`** sur espace en écriture).
- **`Cognition & Sous-Agents`** *(ou **`Sous-Agents & Outils`**)* :
  - Onglets de filtre **`Tous`**, **`Agents`**, **`Conseils`**, **`Phalanges`**, **`Web`**.
  - Suivi **`🔴 Live`** / **`⏸ Pause`** avec bouton flottant **`🔴 Reprendre le suivi temps réel`**, contrôles **`Pause`**, **`Reprendre`**, **`Stop`**, **`Résumer`**, **`Purger (24h)`** / **`Supprimer maintenant`**, et champ d'injection directe de consigne.
- **`Navigateur Web`** :
  - Mode **`🔴 LIVE`** et navigation dans l'historique, bascule **`🎬 Vidéo`** / **`🖼️ Capture`**, téléchargement MP4 ou PNG, épinglage **`📌 Conserver`** / **`📌 Conservée`** (protège de la purge automatique de 30 min), et **`✂️ Recadrer & Envoyer`** (envoie directement une zone recadrée dans le chat).
- **`Applications`** :
  - Affiche les applications web interactives sandboxées, avec pastille **`Actif`** / **`Arrêté`**, bouton de rechargement et fermeture.
- **`Bureau distant`** (menu **`+`** → **`Bureaux distants`**, un bureau par onglet) :
  - Affiche le flux vidéo du poste Windows appairé (ou le panneau de veille **`Local Only`** / **`Remote Console`** lorsqu'aucune diffusion vidéo n'est autorisée), le sélecteur d'écran, le sélecteur des **6 modes canoniques** (**`Local Only`**, **`Remote Console`**, **`User View`**, **`Agent View`**, **`User Control`**, **`Agent Control`**), le bouton rapide **`Reprendre la main`** (affiché lorsque Le Modèle pilote en **`Agent Control`** afin de basculer immédiatement vers **`User View`**), le switch **`Presse-papiers`** (`OFF` par défaut, bloqué en **`Local Only`** et **`Remote Console`**), les contrôles de zoom/pan (**`−`** / **`100%`** / **`+`**, **`Ctrl+Molette`**, pincement à 2 doigts et glisser à 1 doigt hors mode interactif), un bouton clavier tactile affiché sur écran tactile en mode **`User Control`**, un bandeau indiquant si l'accès IA est actuellement lié à une autre conversation avec le bouton **`Utiliser ici`** permettant d'y transférer le bail exclusif, et le bouton d'écoute audio locale du navigateur (strictement distinct de l'écoute IA). Tout changement de mode depuis ECHO-UI déclenche une notification Windows sur le poste et tout changement effectué depuis le poste affiche un toast dans ECHO-UI ; le raccourci Windows **`Ctrl+Alt+Shift+P`** met immédiatement l'agent en Pause (déconnexion complète ; seul L'Utilisateur physiquement sur le PC peut reconnecter depuis le Tray Windows).
- **`Terminal`** (menu **`+`** → **`Console locale`**, **`Consoles SSH`**, **`Consoles PTY`**) & Verrou IA :
  - **Prérequis & Quotas** : conversation enregistrée obligatoire (sans conversation active enregistrée, le message **`Démarrez d'abord une conversation pour ouvrir un terminal`** s'affiche ; sauvegarder d'abord une Conversation temporaire) ; plafond de **2 terminaux locaux**, **8 terminaux SSH** et **4 terminaux PTY Windows** par conversation.
  - **Ouverture & État initial du verrou** : **`Console locale`** (**`Terminal local`**) s'ouvre déverrouillé (**`🔓 Agent autorisé`**) ; les consoles **`Consoles SSH`** et **`Consoles PTY`** Windows s'ouvrent systématiquement verrouillées en **`🔒 Lecture seule`** (bouton ambre en haut à droite de l'en-tête du **`Terminal`**).
  - **Procédure de déverrouillage / reprise de main** : en **`🔒 Lecture seule`**, l'agent peut lire la sortie mais ne peut ni taper, ni exécuter, ni fermer le terminal. **Pour autoriser Écho sur un terminal SSH ou PTY Windows, L'Utilisateur clique sur `🔒 Lecture seule` en haut à droite de l'en-tête du `Terminal` pour le basculer sur `🔓 Agent autorisé`**, puis reclique dessus pour reprendre la main. Un terminal clos reste consultable en mode grisé avec l'état **`Clos`** / **`Terminal clos`** et le bouton **`Reconnecter`**.

---

## 6. `ESPACE DE TRAVAIL`, `RÉGLAGES` (DONT `AUTHENTIFICATION LLM`) & `PANNEAU D'ADMINISTRATION`
- **`Espace de travail`** *(barre latérale gauche — 6 onglets)* :
  1. **`Skills`** : **`Nouvelle compétence`**, **`Éditer`**, **`Supprimer`**.
  2. **`Mémoire`** : filtres **`Tout`**, **`Mes Préférences`**, **`Apprentissages`**, niveaux **`1 - Isolé`** à **`5 - Règle absolue`**, filtre **`★ Règles absolues (Niveau 5)`**, actions **`Nouvelle entrée`**, **`★ Règle absolue`**, **`Éditer`** et **`Supprimer`**.
  3. **`Prompts`** : **`Créer`**, **`Importer un JSON`**, **`Exporter en JSON`** (invocables ensuite via `/commande`).
  4. **`Coffre & Identité`** : stockage chiffré des secrets (aucun secret ne doit être collé dans le chat). Cartes disponibles : **`Corporate (Entreprises & BODACC)`** et **`Emplois & Carrières (Omnisearch)`** (`Clés optionnelles`), **`Google Workspace MCP (Résident)`**, **`Microsoft 365 MCP (Résident)`**, **`Serveurs MCP Distants (HTTP/SSE)`**, **`Serveurs MCP à la demande (npx / uvx)`** (arguments séparés par des espaces dans **`Arguments`**, secrets en couples **`Clé / Valeur`**), **`Serveurs SSH Distants`** (alias, hôte, port, utilisateur, mot de passe/passphrase et/ou clé privée + certificat OpenSSH optionnel), **`Secrets de Workflows n8n`** (**Identifiant court**, rôle, valeur secrète), ainsi que **`+ Secret personnalisé`**. En bas de la page, **`Modifier`** permet une mise à jour partielle en préservant tout champ secret laissé vide.
  5. **`Bureau distant`** : téléchargement de l'agent Windows **`EchoDesktopAgent-Setup.exe`**, génération de code d'appairage jetable 15 min (lien `echo-desktop://`, URL du serveur et code) et gestion des postes appairés ainsi que de leur mode actif et du partage **`Presse-papiers`** (`OFF` par défaut, bloqué en **`Local Only`** et **`Remote Console`** ; contrôles affichés uniquement lorsque le poste est en ligne).
  6. **`Archives`** : recherche dans les conversations archivées, ouvrir, désarchiver, supprimer, **`Désarchiver tout`** et **`Exporter`**.
- **`Réglages`** *(Menu utilisateur → **`Réglages`**, ou `/settings` / `/reglages` — 9 onglets)* :
  - **`Général`**, **`Interface utilisateur`** (incluant **`Autoriser l'emplacement de l'utilisateur`** et **`Activer la mise en file d'attente de message`**), **`Notifications`** (choix du son — **`Écho — Hey !`** par défaut — et **Cibles de notification** Webhooks), **`Raccourcis`**, **`Audio`**, **`Contrôles des données`** (incluant **`Conversations archivées → Ouvrir`** redirigeant vers **`Espace de travail → Archives`**), **`Compte`** (**`Genre grammatical`** et **`Icône ECHO`**), **`À propos`**, et **`Authentification LLM`**.
  - **`Authentification LLM`** *(section **`Profil`**)* :
    - **Connexion Google OAuth2** : 1) cliquer sur **`Connecter avec Google (OAuth2)`** ; 2) exécuter sur son poste la commande SSH affichée et saisir le **`Mot de passe temporaire`** jusqu'à l'affichage de **`Tunnel SSH connecté`** ; 3) cliquer sur **`Ouvrir l'autorisation Google`** et valider dans le navigateur.
    - **Clés API Google AI Studio** : renseigner **`Clé API Primaire`** (et **`Clé API Secondaire`** optionnelle), puis cliquer sur **`Enregistrer`**.
- **`Panneau d'administration`** *(administrateurs uniquement — Menu utilisateur → **`Panneau d'administration`**)* :
  - Onglets **`Utilisateurs`** (lecture seule), **`Fonctions`** (**`Code en lecture seule — Synchronisé depuis /opt/ECHO`**, avec bouton **`Vannes`** permettant à l'administrateur de configurer chaque fonction) et **`Réglages`** (**`Général`** et **`Interface`**).
