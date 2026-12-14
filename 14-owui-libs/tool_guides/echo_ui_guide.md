---
domain_id: echo_ui_guide
version: 6.46.2.1
updated_at: 2026-12-14
name: Guide de l'Interface Utilisateur ECHO-UI (Navigation, Canaux, Vannes, Onglets & Réglages)
description: Parcours pas-à-pas dans l'interface ECHO-UI (barre latérale, canaux multi-utilisateurs, Vannes, filtres, commandes slash, onglets latéraux, Espace de travail, Coffre, Réglages et Authentification LLM) pour guider directement L'Utilisateur.
tools: []
keywords: [interface, ui, user_interface, interface_utilisateur, echo-ui, user_help, aide_utilisateur, where_to_click, ou_cliquer, barre_laterale, sidebar, user_menu, menu_utilisateur, canaux, channels, private_drawer, tiroir_prive, chuchotement, whisper, espace_de_travail, tab, onglet, right_panel, panneau_droit, split_view, admin_panel, panneau_administration, reglages, parametres, settings, vannes, valves, par_defaut, sur_mesure, share_name, partager_mon_nom, override_location, surcharger_ma_position, shortcut, raccourci, slash, voice_mode, mode_vocal, voice_call, appel_vocal, dictation, dictee, temporary_chat, conversation_temporaire, continue_chat, poursuivre, archives, archived_chats, conversations_archivees, local_terminal, terminal_local, ssh_terminal, terminal_ssh, sftp_ui, split_ssh_sftp, onglet_bureau, bureau_distant, remote_desktop, api_priority, schedule_automation, planifier_automatisation, automations, automatisations, task_list, langue_ui, llm_auth, authentification_llm, oauth2, ai_studio, grammatical_gender, genre_grammatical, echo_icon, icone_echo, notifications, webhooks, read_only, lecture_seule, allowed_agent, agent_autorise, export_zip, exporter_zip, compaction_manuelle, mes_preferences, mes_styles, regles_absolues, nouvelle_entree]
---

# MANUEL OPÉRATIONNEL : GUIDAGE UTILISATEUR ECHO-UI (`echo_ui_guide`)

## 1. RÈGLE D'EXPLOITATION POUR LE MODÈLE
- Lorsque L'Utilisateur demande où cliquer, comment configurer un réglage, déverrouiller un terminal, ajouter un secret ou utiliser une commande dans ECHO-UI, Le Modèle **DOIT** fournir le chemin exact pas-à-pas (`Menu → Onglet → Bouton`) avec les intitulés affichés à l'écran.
- Lorsqu'un outil requiert une action humaine préalable ou complémentaire (déverrouillage d'un terminal SSH, ajout d'un secret dans le Coffre, connexion dans **Authentification LLM**, ajustement d'une **Vanne**), Le Modèle **DOIT** indiquer immédiatement la procédure exacte à suivre.
- Il est **ABSOLUMENT INTERDIT** d'exposer des noms de briques internes, de fichiers sources, de routes techniques ou d'identifiants de variables.

---

## 2. BARRE LATÉRALE GAUCHE & MENU UTILISATEUR
- **En-tête & Actions principales** :
  - Icône **Notifications** / **`Inbox`** : vue **`Notifications`** (sans onglets Tout/Non lu), suppression unitaire par entrée et bouton **`Tout effacer`**.
  - Boutons **`Nouvelle conversation`** et **`Recherche`** dans l'historique.
- **Accès rapides épinglés (haut de barre latérale)** :
  - **`Espace de travail`** est épinglé par défaut.
  - **`Calendrier`** et **`Automatisations`** peuvent être épinglés ou désépinglés depuis le menu utilisateur par **`Shift` + clic**.
- **Dossiers & Conversations privées** :
  - Classement par dossiers (glisser-déposer d'une conversation dans un dossier) et par étiquettes ; import rapide d'une conversation en glissant-déposant un fichier `.json` dans la barre latérale.
  - Menu contextuel **`...`** d'une conversation en barre latérale : **`Planifier une automatisation`**, **`Partager`**, **`Télécharger`** (`.json`, `.txt`, `.pdf`), **`Renommer`**, **`Épingler`** / **`Désépingler`**, **`Cloner`**, **`Poursuivre dans un nouveau chat`**, **`Marquer comme non lu`**, **`Déplacer`**, **`Archiver`**, **`Choisir`** (sélection multiple pour export ou suppression groupée), **`Supprimer`** *(astuce : maintenir `Maj` au survol affiche directement l'icône corbeille)*.
- **Menu profil (tout en bas à gauche)** :
  - **`<Nom de l'utilisateur>`** (ouvre **`Réglages → Compte`**), **`Espace de travail`**, **`Calendrier`**, **`Automatisations`**, **`Clavier`** (ouvre **`Réglages → Raccourcis`**), **`Panneau d'administration`** (administrateurs uniquement), **`Réglages`**, indicateur conditionnel **`Utilisateurs connectés`** (selon réglages / droits admin), **`Déconnexion`**.
  - *Raccourcis clavier* : consultables dans **`Réglages → Raccourcis`**.

---

## 3. CANAUX MULTI-UTILISATEURS (`Écho #0` vs `Mon Écho #k`)
- **Créer, Rejoindre & Gérer un Canal** :
  - **Créer** : section **`Canaux`** (barre latérale gauche) → **`+`** (`Nouveau Canal ECHO`) : renseigner le nom, choisir la posture initiale d'**`Écho #0`** et inviter jusqu'à **8 participants**.
  - **Rejoindre** : sur une invitation reçue en barre latérale, cliquer sur **`✅ Accepter`** ou **`❌ Refuser`**.
  - **Indicateurs en barre latérale** : pastille verte pulsante (`Vous avez été cité`, mention non lue), pastille bleue (`Nouveau message`), badge **`✨`** lorsque le Partenaire personnel est en veille.
  - **Menu `...` unifié d'un canal** *(identique en barre latérale et en en-tête de canal)* : **`Retour en haut`**, **`Aperçu`**, **`Planifier une automatisation`** (Maître uniquement ; destination **`Canal`** dans **`Automatisations`**, avec lien **`Voir le canal`** ou état **`Canal cible supprimé`**), **`Télécharger`** (`.json`, `.txt`, `.pdf`), **`Copier`**, **`Imprimer`**, **`Renommer`** (Maître uniquement), **`Quitter le canal`** (membre) / **`Supprimer le canal`** (Maître uniquement).
- **`Écho #0` (IA publique du salon)** :
  - Accessible via le bouton **`Écho #0`** en haut à droite du canal (badge **`@ Appel`** ou **`👂 Autonome`**).
  - Seul le **Maître** peut modifier sa posture — **`@ Sur appel`** (répond uniquement sur mention `@Écho #0`, recommandé) ou **`👂 Autonome`** (intervient spontanément sur blocage, erreur ou demande outillée) — et gérer les membres (**`+ Inviter`** / **`Retirer`**).
  - `Écho #0` n'accède ni à la mémoire personnelle, ni aux secrets du Coffre, ni aux autres conversations des membres ; son routage cognitif hérite des **Vannes** personnelles du Maître.
- **`Mon Écho #k` (Partenaire privé personnel, invisible aux autres membres)** :
  - **Bascule de veille (haut à droite)** : cliquer sur **`⚪ Sur demande · Mon Écho #k`** / **`👂 Veille · Mon Écho #k`** pour alterner en 1 clic entre le mode silencieux (`Sur demande`) et l'écoute active (`Veille`, émettant des chuchotements privés).
  - **Dialogue en aparté** : cliquer sur **`✨ Tiroir privé Écho #k`** (au-dessus de la zone de saisie) pour échanger en privé avec son Écho personnel (lecture seule de ses propres Mémoire, Skills et conversations) ou cliquer sur **`✍️ Réponds pour moi`** (avec consigne optionnelle) afin de générer une proposition de réponse.
  - **Actions sur un chuchotement actif** : **`✅ Oui (Publier)`** publie la réponse dans le salon, **`✏️ Ajuster`** ouvre l'édition du brouillon (**`✏️ Aperçu`** prévisualise), **`❌ Non`** écarte la proposition, et **`💬 Répondre à Écho #k...`** ouvre le tiroir privé.
- **Saisie en canal** : `@` mentionne `@Écho #0` ou un participant ; l'**Appel vocal**, `/compact`, **`Cloner`** (`/fork`, `/dupliquer`), `Conversation temporaire` et `Poursuivre dans un nouveau chat` sont désactivés dans les Canaux.

---

## 4. BARRE SUPÉRIEURE, ZONE DE SAISIE, `VANNES`, FILTRES & COMMANDES `/`
- **En-tête de conversation** :
  - **Barre supérieure & Onglets** : menu **`...`** de la conversation (**`Planifier une automatisation`**, **`Partager`**, **`Télécharger`**, **`Cloner`**, **`Poursuivre dans un nouveau chat`** — migre un résumé distillé, les fichiers et la mémoire vers un fil neuf léger —, **`Déplacer`**, **`Archiver`**, gestion des étiquettes, **`Commentaires`** si activé par l'administrateur). Le bouton **`Tabs`** (avec compteur d'onglets ouverts) est présent en haut à droite **sur bureau comme sur mobile** ; sur bureau, le bouton **`+`** d'ouverture d'onglets et l'icône **`Split screen`** apparaissent dans la barre d'onglets lorsqu'elle est ouverte.
  - Sur une conversation neuve vide : bouton **`conversation temporaire`** (et icône d'enregistrement pour la sauvegarder). En cours d'activité, la barre supérieure affiche également l'indicateur **`Sous-agents`** et le compte à rebours d'un minuteur d'attente actif.
- **Règle d'or des modales `Vannes`** :
  - Tout paramètre laissé au réglage d'usine affiche le libellé **`Par défaut`** sur sa droite. **Pour le modifier, L'Utilisateur DOIT cliquer sur `Par défaut` (qui bascule en `Sur mesure`) afin de révéler la liste déroulante ou le champ**, saisir sa valeur, puis cliquer sur **`Enregistrer`**.
- **Bouton `Vannes` (icône curseurs dans la barre de saisie)** :
  - **`Mode cognitif`** : **`AUTO`** (adaptation dynamique jusqu'au plafond choisi avec repli automatique en cas d'indisponibilité) ou **`MANUAL`** (verrouille le fil principal sur le palier choisi ; les Sous-Agents conservent un repli automatique si nécessaire).
  - **`Modèle cognitif cible`** : palier cible (**`Zéphyr`**, **`Apollon`**, **`Prométhée`**, **`Athéna`**), affiché à droite de la pilule **`Écho`** (infobulle **`Cortex Auto`** / **`Cortex Manuel`**).
  - **`Politique de réflexion`** : effort de réflexion de l'orchestrateur principal — **`AUTO`** (défaut : nominal avec Boost ponctuel sur le tour), **`DEFAULT`** (nominal fixe), **`CUT`** (-1 cran économique fixe), **`BOOST`** (+1 cran fixe) ou **`MAX`** (maximum du modèle).
  - **`Autoriser les crédits payants`** : autoriser les crédits Google One AI (OAuth2, désactivé par défaut).
  - **`Priorité API`** : **`AUTO`** (défaut : escalade automatique en cas d'indisponibilité avant repli), **`FLEX`** (hors pic), **`STANDARD`** (normal) ou **`PRIORITY`** (haute priorité).
  - **`Cascades maximales par tour`** : nombre maximal de tentatives de repli par tour (`3..10`, défaut `5`).
  - **`Relances automatiques max`** : nombre maximal de relances automatiques sur réponse tronquée par limite de longueur (`1..10`, défaut `2`).
- **Menu `+` de la zone de saisie (Fichiers, Filtres & Vannes d'outils)** :
  - **Pièces jointes & autorisations** : **`Téléverser des fichiers`** (jusqu'à **4 Go** avec progression en `%` ; glisser-déposer et copier-coller supportés), **`Prise de vue`** (caméra ou capture d'écran), **`Joindre des fichiers`** et **`Autorisations d'outils`** (**`Accès complet`** / **`Demander une approbation`** / **`Auto`**).
  - **Partager son nom, surcharger sa localisation ou piloter la compaction** : ouvrir **`+`** (ou cliquer sur la pastille du filtre dans la barre de saisie) → cliquer sur l'icône **`Vannes`** de **`ECHO - Contexte personnel utilisateur`** (**`Partager mon nom`** pour partager son nom, **`Surcharger la localisation`** pour saisir une ville ou adresse) ou de **`ECHO - Compaction du contexte`** (**`Activer la compaction automatique`** au seuil de 60 %) ; la compaction reste déclenchable manuellement via `/compact` (`/compacter`) dès `> 20 %`, même si **`Activer la compaction automatique`** est désactivé.
  - **Régler un module d'outils** : **`+` → `Outils`** → icône **`Vannes`** en face de **`ECHO - Orchestration de conseil`** (tours par round d'un Conseil), **`ECHO - Planificateur stratégique`** (profondeur des sous-tâches), **`ECHO - Moteur de navigation`** (mode `desktop`/`mobile` et grille navigateur), **`ECHO - Recherche Web souveraine`** (nombre de résultats) ou **`ECHO - Éditeur Codex`** (modèle d'édition assistée).
- **Jauge de contexte, Barre de tâches & Badge `WebGPU`** :
  - Un **clic** sur la jauge de contexte affiche le détail des jetons, **`Compactions : #N (X tours)`**, l'identité Google active et les quotas Cloud (fenêtres de 5 heures et hebdomadaire) ; un **double-clic** force le rafraîchissement immédiat. Il n'y a **pas** de bouton Compacter dans la jauge : le déclenchement manuel s'effectue exclusivement via **`/compact`** ou **`/compacter`** au-delà de `20 %` dans la zone de saisie.
  - **Barre de tâches unifiée** : lorsqu'une liste de tâches ou un plan est actif, une barre repliable **`X sur Y tâches terminées`** (avec badge rouge **`N en échec`** le cas échéant) apparaît au-dessus de la zone de saisie ; si elle est liée à un plan, le bouton **`Voir le plan`** ouvre le plan dans **`Codex & Fichiers → Plans [LECTURE SEULE]`**.
  - Le badge **`WebGPU`** indique l'état du moteur sémantique local.
- **Commandes `/` & Voix** :
  - **Commandes Écho** : `/help` (`/aide`), `/status` (`/statut`), `/plan` (élabore un plan formel sans exécution avant validation), `/goal` (exécution autonome continue par Sous-Agents), `/résumé` (`/resume`), `/rédacteur` (`/redacteur`, lié directement à **`Espace de travail → Mémoire → Mes Styles`**), `/coach`, `/prof`, `/persona`.
  - **Raccourcis UI & Prompts** : `/temporary`, `/fork` (`/dupliquer`), `/compact` (`/compacter`, compaction manuelle du contexte au-delà de `20 %`, désactivée en conversation temporaire et en Canal), `/settings` (`/reglages`, `/réglages`), `/comments` (disponible uniquement si activé par l'administrateur), ainsi que les prompts personnels créés dans **`Espace de travail → Prompts`**. (`:nom` ouvre le sélecteur d'émojis ; `@` est actif uniquement en Canal).
  - **Voix** : icône micro (infobulle **`Dicter`**) et **`Mode vocal`** (appel mains-libres bidirectionnel avec caméra et partage d'écran, désactivé en Canal).
- **Blocs de code, Compaction & Actions sous chaque message** :
  - Chaque bloc de code propose **`Envoyer au Codex`** (enregistre dans `Main` et ouvre **`Codex & Fichiers`**).
  - Sous chaque message : **`Imprimer / PDF`** et **`Fork chat`** / embranchement de la conversation depuis ce message.
  - Sur une longue session compactée, un séparateur **`Compaction #N · X tours consolidés`** et le bouton **`Charger les messages précédents`** permettent de réafficher l'historique antérieur à la demande.

---

## 5. ONGLETS DE SESSION (`+` / `Tabs`) & SPLIT VIEW
Pour afficher le chat et un outil côte à côte, glisser un onglet vers un bord de l'écran ou cliquer sur **`Split screen`** dans la barre d'onglets lorsqu'elle est ouverte.
- **`Codex & Fichiers`** :
  - Sélecteur de conversation (**`📍 Session actuelle`** ou consultation en lecture seule d'une autre conversation) et 5 espaces : **`Main [LECTURE-ÉCRITURE]`**, **`Sandbox [LECTURE-ÉCRITURE]`**, **`Plans [LECTURE SEULE]`**, **`Generated [LECTURE SEULE]`**, **`Files [LECTURE SEULE]`**.
  - Barre supérieure et arborescence : bouton **`Exporter (.zip)`** (`Main`, `Sandbox`, `Generated`), **`Nouveau fichier`**, **`Nouveau dossier`**, **`Renommer`**, **`Supprimer`** (ou **`Détacher de la conversation`** dans **`Files [LECTURE SEULE]`**).
  - Édition & Consultation : sauvegarde **`Ctrl+S`** / **`Enregistrer (Commit)`**, bascule **`Code`** / **`👁️ Aperçu`**, actions **`Importer (PC → Codex)`**, **`Exporter / Télécharger (Codex → PC)`**, **`Copier`**, **`Imprimer`**.
  - Édition assistée par IA : prévisualisation **`Diff IA`** / **`Texte complet`**, puis **`✅ Accepter & Commiter`**, **`✏️ Appliquer dans l'éditeur`** ou **`❌ Rejeter`**.
  - Historique des révisions : barre chronologique basse (**`◀`**, **`Archive · <commit>`**, **`▶`**, **`Revenir au présent`**, **`Restaurer`** sur espace en écriture).
- **`Sous-Agents & Outils`** :
  - 2 vues : **`Conversations`** (sélecteur de groupe/agent + pastilles membres **`Tous (N)`**) et **`Appels d'outils`** (filtres **`Toute la session`**, **`Orchestrateur`**, **`Sous-agents`**, **`Ce groupe`**).
  - Contrôles de suivi et cycle de vie : **`⏸ Pause`**, **`▶ Reprendre (+N)`**, **`⏹ Stop`**, **`✕ Fermer`** (archive 24h **`🗄️ Purgé (Lecture seule)`**), **`🗑️ Supprimer définitivement`**, et champ d'injection directe de consigne.
- **`Navigateur Web`** :
  - Indicateurs **`🔴 EN DIRECT`** / **`⏸️ DIFFÉRÉ`**, bouton **`🔴 Retour au temps réel`**, navigation dans l'historique, bascule **`🎬 Voir l'action`** / **`🖼️ Image HD`**, bouton **`🎬 Clips`**, épinglage **`📌 Conserver`** / **`📌 Conservée`**, **`✂️ Recadrer`** (`Annuler`/`Appliquer`, pour copier ou exporter en PNG), **`📋 Copier`** et **`💾 Exporter PNG`**.
- **`Applications`** :
  - Affiche les applications web interactives sandboxées, avec pastille **`Actif`** / **`Arrêté`**, bouton de rechargement et fermeture.
- **`Bureau distant`** (menu **`+`** → **`Bureaux distants ▸`**, Windows 11 uniquement, un bureau par onglet) :
  - Affiche le flux vidéo du poste Windows 11 appairé (ou le panneau de veille **`Local Only`** / **`Remote Console`** avec boutons rapides **`Passer en User View`** / **`Passer en User Control`**), le sélecteur d'écran, le sélecteur de fréquence **`12 i/s`** / **`24 i/s`**, les boutons **`Actualiser l'image`** et **`Paramètres PC`** (ouvre **`Espace de travail → Bureau distant`**), le sélecteur des **6 modes canoniques** (**`Local Only`**, **`Remote Console`**, **`User View`**, **`Agent View`**, **`User Control`**, **`Agent Control`**), le bouton rapide **`Reprendre la main`** (affiché lorsque Le Modèle pilote en **`Agent Control`** afin de basculer immédiatement vers **`User View`**), le switch **`Presse-papiers`** (`OFF` par défaut, bloqué en **`Local Only`** et **`Remote Console`**), les contrôles de zoom/pan (**`−`** / **`100%`** / **`+`**, **`Ctrl+Molette`**, pincement à 2 doigts et glisser à 1 doigt hors mode interactif), un bouton clavier tactile affiché sur écran tactile en mode **`User Control`**, un bandeau indiquant si l'accès IA est actuellement lié à une autre conversation avec le bouton **`Utiliser ici`** permettant d'y transférer le bail exclusif, et le bouton d'écoute audio locale du navigateur (strictement distinct de l'écoute IA). Tout changement de mode depuis ECHO-UI déclenche une notification Windows sur le poste et tout changement effectué depuis le poste affiche un toast dans ECHO-UI ; le raccourci Windows **`Ctrl+Alt+Shift+P`** met immédiatement l'agent en Pause (déconnexion complète ; seul L'Utilisateur physiquement sur le PC peut reconnecter depuis le Tray Windows).
- **`Consoles`** (menu **`+`** → **`Console locale`**, **`Consoles SSH ▸`**, **`Consoles PTY ▸`**, **`Bureaux distants ▸`**) & **Verrou IA / Explorateur SFTP** :
  - **Prérequis & Quotas** : conversation enregistrée obligatoire (sans conversation active enregistrée, le message **`Démarrez d'abord une conversation pour ouvrir un terminal`** s'affiche ; sauvegarder d'abord une Conversation temporaire) ; plafond de **2 terminaux locaux**, **8 terminaux SSH** et **4 terminaux PTY Windows** par conversation.
  - **Ouverture & État initial du verrou** : **`Console locale`** (**`Terminal local`**) s'ouvre déverrouillé (**`🔓 Agent autorisé`**) ; les consoles **`Consoles SSH ▸`** et **`Consoles PTY ▸`** Windows s'ouvrent systématiquement verrouillées en **`🔒 Lecture seule`** (bouton ambre en haut à droite de l'en-tête du terminal).
  - **Procédure de déverrouillage / reprise de main** : en **`🔒 Lecture seule`**, l'agent peut lire la sortie mais ne peut ni taper, ni exécuter, ni fermer le terminal. **Pour autoriser Écho sur un terminal SSH ou PTY Windows, L'Utilisateur clique sur `🔒 Lecture seule` en haut à droite de l'en-tête du terminal pour le basculer sur `🔓 Agent autorisé`**, puis reclique dessus pour reprendre la main. Un terminal clos reste consultable en mode grisé avec l'état **`Clos`** / **`Terminal clos`** et le bouton **`Reconnecter`**.
  - **Explorateur SFTP intégré (sur console SSH)** : bascule **`SSH | Split | SFTP`** dans l'en-tête, bouton **`Re-tester`**, menu des **4 droits agent pour ce chat** (**`SSH Lecture`**, **`SSH Exécution`**, **`SFTP Lecture`**, **`SFTP Écriture`**, **`Réinitialiser (défaut)`**), navigation par fil d'Ariane / **`Dossier parent`**, **`Rafraîchir`**, **`Nouveau dossier`**, **`Renommer`**, **`Supprimer`**, **`Envoyer depuis ECHO`** (depuis `Main (Codex)` ou `Sandbox`, avec **`Écraser si existant`**) et **`Importer dans ECHO`** (vers `Main (Codex)` ou `Sandbox`, avec **`Inclure le contenu du dossier (récursif)`**).

---

## 6. `ESPACE DE TRAVAIL`, `RÉGLAGES` (DONT `AUTHENTIFICATION LLM`) & `PANNEAU D'ADMINISTRATION`
- **`Espace de travail`** *(barre latérale gauche — 6 onglets)* :
  1. **`Skills`** : **`Nouvelle compétence`**, **`Éditer`**, **`Supprimer`**.
  2. **`Mémoire`** : onglets **`Tout`**, **`Mes Préférences`**, **`Apprentissages`** et **`Mes Styles`** (lié directement à la commande `/rédacteur` : styles d'écriture personnels par destinataire ou cadre, avec marqueurs et exemples de sa main), recherche + **`Filtrer`**, sélecteur **`Toutes les importances`** (**`1 - Isolé`**, **`2 - Occasionnel`**, **`3 - Utile`**, **`4 - Majeur`**, **`5 - Règle absolue`**), filtre **`★ Règles absolues (Niveau 5)`**, création via **`Nouvelle entrée`** (**`Identifiant unique (optionnel)`**, **`Catégorie`**, **`Niveau d'importance`**, **`Contenu`**, **`Tags (séparés par des virgules)`** → **`Enregistrer`**), et actions sur carte **`★ Règle absolue`**, **`Éditer`** (permet également d'abaisser un niveau d'importance) et **`Supprimer`**.
  3. **`Prompts`** : **`Créer`**, **`Importer un JSON`**, **`Exporter en JSON`** (invocables ensuite via `/commande`).
  4. **`Coffre & Identité`** : stockage chiffré des secrets (aucun secret ne doit être collé dans le chat). En haut de l'onglet, l'encadré **`Droits agent par défaut (SSH & SFTP)`** règle par défaut **`SSH Lecture`**, **`SSH Exécution`**, **`SFTP Lecture`** et **`SFTP Écriture`**. Cartes disponibles : **`Corporate (Entreprises & BODACC)`** et **`Emplois & Carrières (Omnisearch)`** (`Clés optionnelles`), **`Google Workspace MCP (Résident)`**, **`Microsoft 365 MCP (Résident)`**, **`Serveurs MCP Distants (HTTP/SSE)`**, **`Serveurs MCP à la demande (npx / uvx)`** (arguments séparés par des espaces dans **`Arguments`**, secrets en couples **`Clé / Valeur`**), **`Serveurs SSH Distants`** (alias, hôte, port, utilisateur, mot de passe/passphrase et/ou clé privée + certificat OpenSSH optionnel), **`Secrets de Workflows n8n`** (**Identifiant court**, rôle, valeur secrète), ainsi que **`+ Secret personnalisé`**. En bas de la page, **`Mettre à jour`** permet une mise à jour partielle en préservant tout champ secret laissé vide.
  5. **`Bureau distant`** : réservé à l'**Agent Windows 11 uniquement**, boutons **`Télécharger le pack prêt à l'emploi (.zip)`** (recommandé) et **`Télécharger l'installeur seul (.exe)`**, génération de code d'appairage jetable 15 min avec boutons **`Ouvrir EchoDesktopAgent`** et **`Copier le lien complet`** (URL du serveur et code), et gestion des postes appairés ainsi que de leur mode actif et du partage **`Presse-papiers`** (`OFF` par défaut, bloqué en **`Local Only`** et **`Remote Console`** ; contrôles affichés uniquement lorsque le poste est en ligne).
  6. **`Archives`** : recherche dans les conversations archivées, ouvrir, désarchiver, supprimer, **`Désarchiver tout`** et **`Exporter`**.
- **`Réglages`** *(Menu utilisateur → **`Réglages`**, ou `/settings` / `/reglages` — 9 onglets)* :
  - **`Général`** (incluant **`Langue`** avec les **6 langues ECHO complètes** : `Français`, `English`, `Español`, `Deutsch`, `Italiano`, `Português`), **`Interface utilisateur`** (incluant **`Autoriser l'emplacement de l'utilisateur`** et **`Activer la mise en file d'attente de message`**), **`Notifications`** (choix du son — **`Écho — Hey !`** par défaut — et **Cibles de notification** Webhooks), **`Raccourcis`**, **`Audio`**, **`Contrôles des données`** (incluant **`Conversations archivées → Ouvrir`** redirigeant vers **`Espace de travail → Archives`**), **`Compte`** (**`Genre grammatical`** et **`Icône ECHO`**), **`À propos`**, et **`Authentification LLM`** (onglet de **1er niveau** dans le groupe **`Profil`** de la colonne de gauche).
  - **`Authentification LLM`** *(groupe **`Profil`**)* :
    - **Connexion Google OAuth2** : 1) cliquer sur **`Connecter avec Google (OAuth2)`** ; 2) exécuter sur son poste la commande SSH affichée et saisir le **`Mot de passe temporaire`** jusqu'à l'affichage de **`Tunnel SSH connecté`** ; 3) cliquer sur **`Ouvrir l'autorisation Google`** et valider dans le navigateur.
    - **Clés API Google AI Studio** : renseigner **`Clé API Primaire`** (et **`Clé API Secondaire`** optionnelle), puis cliquer sur **`Enregistrer`**.
- **`Panneau d'administration`** *(administrateurs uniquement — Menu utilisateur → **`Panneau d'administration`**)* :
  - Onglets **`Utilisateurs`** (lecture seule), **`Fonctions`** (**`Code en lecture seule — Synchronisé depuis /opt/ECHO`**, avec bouton **`Vannes`** permettant à l'administrateur de configurer chaque fonction) et **`Réglages`** (**`Général`** et **`Interface`**).
