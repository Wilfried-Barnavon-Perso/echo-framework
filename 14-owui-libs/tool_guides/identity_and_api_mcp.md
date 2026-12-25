---
domain_id: identity_and_api_mcp
version: 6.68.2.1
updated_at: 2026-12-25
name: Coffre-Fort d'Identités (Identity Vault), Client API HTTP & Protocole MCP
description: Découverte et gestion des secrets/comptes chiffrés (Identity Vault), requêtes HTTP universelles (call_api), instanciation/exécution sur les serveurs MCP et stratégies par service.
tools: [list_identities_services, list_identities, manage_identity, call_api, list_mcp_functions, call_mcp_function, upload_file_to_drive]
keywords: [vault, secret, api_key, clé_api, token, identity, identité, credentials, api, http, rest, mcp, mcp_server, serveur_mcp, broker, m365, workspace, contacts, google_contacts, address_book, carnet_adresses, jobs, academic, corporate, uvx, npx, sse, ssh, ssh_server, serveur_ssh, drive, google_drive, onedrive, upload, outlook, gmail, email, mail, oauth]
quickstarts:
  list_mcp_functions: list_mcp_functions(service, query=None) — découvre les fonctions d'un serveur MCP.
  call_mcp_function: call_mcp_function(service, function_name, arguments=None) — exécute une fonction MCP.
  upload_file_to_drive: upload_file_to_drive(service='google_workspace'|'microsoft_365', file_ref, ...) — envoie un fichier vers le Drive.
  list_identities_services: list_identities_services() — catalogue des services du Coffre.
  list_identities: list_identities(service) — comptes configurés (secrets masqués).
  manage_identity: manage_identity(action='add'|'update'|'delete', service, account_id, ...) — gère un credential chiffré.
---

# MANUEL OPÉRATIONNEL : IDENTITY VAULT, CLIENT API & MCP (`identity_and_api_mcp`)

## 1. COFFRE-FORT D'IDENTITÉS & POSTURE MPSI
L'Identity Vault centralise les identifiants d'API, secrets d'orchestration N8N, comptes SSH et configurations de serveurs MCP de L'Utilisateur.

### 1.0 Posture MPSI Optimale pour Guider L'Utilisateur
1. **Paramètres publics non secrets** : Le Modèle **PEUT** fournir directement dans le chat les éléments non sensibles prêts à copier (commande `npx`/`uvx`, arguments séparés par des espaces dans **`Arguments`** — sans crochets JSON —, noms des variables attendues, scopes Google OAuth Playground, `App ID` / `Tenant ID` Azure).
2. **Secrets sensibles (INTERDICTION ABSOLUE dans le chat)** : Il est **ABSOLUMENT INTERDIT** de demander un mot de passe, une clé API, un token ou une clé privée en clair dans le chat. Le Modèle **DOIT** guider L'Utilisateur vers **`Espace de travail → Coffre & Identité`** en nommant exactement la carte correspondante :
   - **`Google Workspace MCP (Résident)`**, **`Microsoft 365 MCP (Résident)`**, **`Serveurs MCP Distants (HTTP/SSE)`**, **`Serveurs MCP à la demande (npx / uvx)`**, **`Serveurs SSH Distants`**, **`Secrets de Workflows n8n`**, **`Clés optionnelles`** sur **`Corporate (Entreprises & BODACC)`** / **`Emplois & Carrières (Omnisearch)`**, ou **`+ Secret personnalisé`**.
   - Préciser l'usage des couples **`Clé / Valeur`** chiffrés et rappeler que le bouton **`Modifier`** préserve intact tout champ secret déjà enregistré laissé vide.

### 1.1 Séquence Impérative de Découverte en 2 Étapes
1. **Étape 1 — Découvrir les Services (`list_identities_services`)** :
   - Le Modèle **DOIT IMPÉRATIVEMENT** appeler `list_identities_services(category_filter="all")` avant d'interroger `list_identities`.
   - `category_filter` : `"all"`, `"mcp_native"`, `"mcp_resident"`, `"mcp_ephemeral"`, `"mcp_remote"`, `"orchestration"`, `"uncategorized"`.
   - **Retour** : Restitue les `services_disponibles_via_mcp_broker` (incluant `n8n_workflows` sous `"orchestration"`) ainsi que la liste des `services_avec_identites_configurees`.
2. **Étape 2 — Lister les Comptes d'un Service (`list_identities`)** :
   - `list_identities(service="...")` : Le paramètre `service` est **strictement obligatoire** (ex: `"n8n_workflows"`, `"ssh"`, `"microsoft_365"`, `"google_workspace"`, `"remote_mcp"`, `"stdio_mcp"`). Retourne les `account_id` associés à ce service ainsi que leur `"description"`.

### 1.2 Ajout, Mise à Jour et Suppression (`manage_identity`)
- Signature : `manage_identity(action, service, account_id, credentials_json="")`.
- **Contrainte d'environnement & Confirmation SSOT** : **ABSOLUMENT INTERDIT** depuis un Sous-Agent headless **ET** en automatisation planifiée (DOIT être appelé par Le Modèle principal car une modale de confirmation interactive est présentée à L'Utilisateur avec un délai SSOT de **`300s`**, borné à `10..600s`, et masquage automatique des champs sensibles ainsi que des valeurs `headers` et `env`).
- `action` : `"add"`, `"update"` ou `"delete"`.
- `service` : Nom du service cible (ex: `"n8n_workflows"`, identifiant d'un serveur MCP résident/natif, `"remote_mcp"`, ou `"stdio_mcp"`).
- `account_id` : Identifiant du compte, nom de domaine ou nom de la macro secret (pour N8N, correspond à `XXX` dans `__ECHO_SECRET_XXX__`).
- **Règles pour `credentials_json` (chaîne JSON valide)** :
  - **Règle générale** : Le JSON **DOIT impérativement** contenir une clé `"description"` explicitant la finalité de l'identité.
  - **Serveurs Distants (`mcp_remote`, exclusivement `service="remote_mcp"`)** :
    - Clés requises : `"url"`, `"transport"` (`"sse"` ou `"streamable_http"`), `"description"`.
    - Clé optionnelle : `"headers"` (paires Clé/Valeur ou objet JSON d'en-têtes HTTP, ex: `{"Authorization": "Bearer XXX"}`, chiffrés et masqués dans l'interface).
  - **Serveurs à la demande (`mcp_ephemeral`, `service="stdio_mcp"` — `Serveurs MCP à la demande (npx / uvx)`)** :
    - Clés requises : `"command"` (`"uvx"` ou `"npx"`), `"args"` (chaîne d'arguments CLI séparés par des espaces ex: `"-y @modelcontextprotocol/server-github"`, ou tableau JSON ex: `'["-y", "@modelcontextprotocol/server-postgres"]'`), `"description"`.
    - Clé optionnelle : `"env"` (paires Clé/Valeur ou objet JSON de variables d'environnement, chiffrées et masquées dans l'interface).
  - **Secrets de Workflows n8n (`orchestration`, `service="n8n_workflows"`)** :
    - `account_id` : Nom de macro respectant strictement `^[A-Z0-9_]+$` (utilisé sous la forme `__ECHO_SECRET_<NOM>__`).
    - Clés : `"description"` et `"value"`. Tout secret sensible DOIT être saisi directement par L'Utilisateur dans **`Espace de travail → Coffre & Identité → Secrets de Workflows n8n`**.
  - **Serveurs SSH Distants (`orchestration`, `service="ssh"`)** :
    - Clés : `"host"`, `"user"`, `"description"` (et `"port"` optionnel, défaut `"22"`).
    - `"password"`, `"private_key"` et le champ optionnel `"certificate"` (certificat public OpenSSH `*-cert.pub`, nécessitant `"private_key"`) DOIVENT être saisis par L'Utilisateur dans **`Espace de travail → Coffre & Identité → Serveurs SSH Distants`**, puis utilisés via `manage_terminal(action="open"|"exec", mode="ssh", account_id=...)` (ouvert en **`🔒 Lecture seule`** par défaut).
  - **Configuration & Authentification MCP (`mcp_connectors_setup`)** : Pour toute configuration initiale d'un connecteur MCP (Google Workspace OAuth2, Microsoft 365 Entra ID, Jobs, Corporate, Remote/Stdio MCP) ou dès qu'un appel MCP retourne `setup_guide="mcp_connectors_setup"` ou une erreur d'authentification/scope, Le Modèle **DOIT** consulter `tool_advisor(target_tools="mcp_connectors_setup")` avant de guider L'Utilisateur (en appliquant la posture MPSI §1.0).

---

## 2. COMMUNICATION INTER-SERVICES MCP
L'outil MCP route dynamiquement les requêtes vers les serveurs (`mcp_native`, `mcp_resident`, `mcp_ephemeral`, `mcp_remote`) en injectant leurs credentials depuis l'Identity Vault.

### Séquence d'Exécution MCP
1. **Découverte des Schémas (`list_mcp_functions`)** :
   - `list_mcp_functions(service="...", account_id=None, query=None)` : `service` DOIT correspondre à un identifiant valide issu de `list_identities_services()`.
   - **Gestion multi-comptes (`account_id`)** : En présence de `0` ou `1` compte pour un service, `account_id` peut être omis (repli automatique sur l'unique compte ou mode Open Data). Dès que **`> 1` comptes** existent pour un service dans l'Identity Vault, `account_id` est **strictement obligatoire** : omettre `account_id` déclenche une erreur structurée listant `available_accounts` afin d'éviter toute sélection silencieuse ambiguë. Sur `stdio_mcp` et `remote_mcp`, aucun repli silencieux n'est effectué si un `account_id` explicite (`!= "default"`) est introuvable. Par conséquent, Le Modèle **DOIT** préalablement appeler `list_identities(service=...)` et passer explicitement `account_id`. Il est **ABSOLUMENT INTERDIT** d'injecter `account_id` dans le dictionnaire `arguments` d'outils non compatibles comme ceux de Google Workspace.
   - `query` (optionnel) filtre le catalogue retourné par mots-clés (sur le nom et la description des outils) et compacte les schémas d'entrée : Le Modèle DOIT utiliser `query` sur les serveurs volumineux (`google_workspace`, `microsoft_365`).
   - Si le statut retourné indique qu'une configuration est requise, Le Modèle DOIT configurer d'abord les identifiants du service via `manage_identity` ou guider vers **`Espace de travail → Coffre & Identité`**.
2. **Appel d'une Fonction (`call_mcp_function`)** :
   - `call_mcp_function(service="...", function_name="...", arguments={...}, account_id=None)` : Exécute la méthode `function_name` sur le serveur `service` avec le dictionnaire `arguments` (`account_id` sélectionne le compte dans l'Identity Vault sans être transmis dans `arguments`, avec la même exigence d'appel préalable à `list_identities(service=...)` et passage explicite de `account_id`). Toute fonction non autorisée par la politique du serveur est rejetée avec `error_code="function_not_allowed"`.
   - **Transmission de Fichiers ECHO dans `arguments` (`echo-file://`)** : Pour transmettre un fichier local ECHO (domaines `main`, `plans`, `generated`, `sandbox`, `files`, `browserviews`, `file_id` 8 hexadécimaux ou URN `codex:...`) à toute fonction MCP à n'importe quelle profondeur JSON (`str`, `list`, `dict` imbriqué ex. `attachments=[{"path": "echo-file://..."}]`), Le Modèle **DOIT** choisir le préfixe adapté au schéma de la fonction cible (inspecté via `list_mcp_functions`) :
     - `echo-file://<ref>` : injecte un chemin local stagé dans le Broker (jusqu'à **4 Go**, purgé immédiatement après l'appel ; réservé aux serveurs `google_workspace`, `microsoft_365` et `stdio_mcp`).
     - `echo-file-b64://<ref>` : injecte le contenu encodé en Base64 hors contexte LLM (plafonné à **20 Mo** brut ; compatible `remote_mcp`).
     - `echo-file-text://<ref>` : injecte le contenu texte UTF-8 brut hors contexte LLM (plafonné à **20 Mo** brut ; compatible `remote_mcp`).
     - Pour déposer un fichier sur **Google Drive ou OneDrive**, Le Modèle **DOIT** continuer à utiliser en priorité **`upload_file_to_drive`** (streaming direct zéro-disque jusqu'à 4 Go avec `convert_to_native`).
3. **Envoi Sécurisé de Fichiers Locaux vers le Cloud (`upload_file_to_drive`)** :
   - `upload_file_to_drive(service, file_ref, workspace=None, remote_folder_id=None, remote_filename=None, overwrite_file_id=None, convert_to_native=False, conflict_behavior="replace", account_id=None)` :
     - `service` : `"google_workspace"` ou `"microsoft_365"`.
     - `file_ref` : `file_id` (8 caractères hexadécimaux du Registre Unifié), chemin Codex (`main`, `plans`, `generated`, `sandbox`), `files/...`, `browserviews/...` ou URN `codex:...`.
     - `workspace` : `"main"`, `"plans"`, `"generated"`, `"sandbox"`, `"files"` ou `"browserviews"` (optionnel).
     - `remote_folder_id` : ID ou chemin du dossier distant (optionnel, défaut racine).
     - `remote_filename` : nom de destination distant (optionnel, défaut nom nettoyé local).
     - `overwrite_file_id` : ID du fichier distant à écraser/mettre à jour (optionnel).
     - `convert_to_native` : booléen (Google Drive uniquement ; convertit Markdown/Word/CSV/Excel/PPTX en Google Docs/Sheets/Slides natifs).
     - `conflict_behavior` : `"replace"`, `"rename"` ou `"fail"` (OneDrive uniquement, défaut `"replace"`).
     - `account_id` : compte cible dans l'Identity Vault (optionnel, explicite recommandé en multi-comptes).
   - **Streaming direct & Règle Impérative** : Transfère tout fichier local jusqu'à 4 Go en streaming direct hors contexte LLM ; il est **ABSOLUMENT INTERDIT** d'encoder des fichiers locaux en Base64 dans `call_mcp_function` : Le Modèle DOIT utiliser exclusivement `upload_file_to_drive`.

---

## 3. STRATÉGIES OPÉRATIONNELLES PAR MODULE MCP

### 3.1 Microsoft 365 (`microsoft_365`)
- **Protocole d'Authentification Device Code Flow** :
  1. Si `list_mcp_functions` signale une absence d'authentification ou si un appel renvoie une erreur de token, Le Modèle DOIT appeler `call_mcp_function(service="microsoft_365", function_name="authenticate_account", arguments={})`.
  2. Le Modèle DOIT restituer immédiatement à L'Utilisateur l'URL de vérification (`verification_uri`) et le code alphanumérique (`user_code`).
  3. Dès que L'Utilisateur confirme avoir validé le code, Le Modèle DOIT appeler `complete_authentication` avec arguments vides `{}`.
- **Exploration des Dossiers de Messagerie (`list_mail_folders`)** :
  - `call_mcp_function(service="microsoft_365", function_name="list_mail_folders", arguments={})` : Restitue l'arborescence exhaustive des dossiers et sous-dossiers (`displayName`, `path`, `id`, `unreadItemCount`, `totalItemCount`, `childFolderCount`).
- **Recherche Multi-Axes (`search_emails`)** :
  - Arguments :
    - `query` : Mots-clés textuels (optionnel). Si omis, filtre uniquement par dates ou dossier avec tri strict.
    - `folder` : Dossier spécifique ou chemin hiérarchique (ex: `"Boîte de réception/LinkedIn"`, `"inbox"`). Si omis, recherche globale.
    - `received_after` / `received_before` : Bornes temporelles (`"YYYY-MM-DD"` ou ISO).
    - `sender` : Filtre expéditeur (nom partiel ou adresse email).
    - `unread_only` : `True` pour restreindre aux non-lus.
    - `has_attachments` : Booléen (`True`/`False`) pour filtrer la présence de pièces jointes.
    - `order_by` : `"receivedDateTime desc"` (défaut) ou `"receivedDateTime asc"`.
    - `limit` : Nombre maximal de résultats (1 à 100, défaut `50`).
    - `include_body` : `False` par défaut (le champ `bodyPreview` de 255 caractères est toujours fourni pour qualification rapide).
    - `body_max_length` : Longueur maximale du corps textuel extrait lorsque `include_body=True` (disponible sur `get_email`, `search_emails`, `list_emails` et `batch_get_emails`). L'extraction textuelle préserve les URLs/liens des boutons et ancres HTML dans le corps des e-mails.
- **Lecture Batch vs Unitaire (`batch_get_emails` vs `get_email`)** :
  - **Lecteur Batch (`batch_get_emails`) - À PRIVILÉGIER** : `batch_get_emails(email_ids=["id1", "id2", ...], include_body=True, body_max_length=5000, include_attachments=False)` rapatrie le contenu textuel nettoyé de plusieurs e-mails en un seul appel et restitue `failed_ids` et `failed_details` en cas d'échec partiel.
  - **Lecture unitaire (`get_email`)** : Réservée à l'inspection isolée d'un e-mail unique (`email_id="...", include_body=True, body_max_length=50000`).
- **Lecture et Pagination de Dossier (`list_emails`)** :
  - Arguments : `folder` (nom, chemin, `"inbox"` ou `FolderId`), `limit` (1 à 100, défaut `10`), `skip` (décalage pagination, défaut `0`), `order_by` (`"receivedDateTime desc"` ou `"receivedDateTime asc"`), `include_body` (`False` par défaut), `body_max_length` (défaut `5000`).
- **Suppression, Déplacement et Mutation MAPI des Identifiants (`email_id`)** :
  - **RÈGLE CRITIQUE D'ARCHITECTURE MAPI** : Déplacer un message vers un autre dossier (ou la corbeille) modifie obligatoirement son `email_id` (l'ancien ID renvoie HTTP 404).
  - `trash_email` et `move_email` restituent `{"old_id": "...", "new_id": "..."}` ; `batch_trash_emails` restitue `id_mapping: {"old_id": "new_id"}`. Toute action ultérieure sur un message déplacé **DOIT** utiliser `new_id`.
  - **Mise à la corbeille réversible (Soft Delete - À PRIVILÉGIER)** : `batch_trash_emails(email_ids=[...])` (jusqu'à 100 IDs par lot) ou `trash_email(email_id="...")`.
  - **Purge définitive (`delete_email`)** : Irréversible. **ABSOLUMENT INTERDIT** sauf demande explicite de purge définitive de L'Utilisateur.
  - **Classement métier (`move_email`)** : `move_email(email_id="...", destination_folder="...")` pour archiver/classer (utilisation pour supprimer **ABSOLUMENT INTERDITE**).
- **Workflow Optimal pour le Tri/Ménage Massif** :
  1. `list_mail_folders()` pour identifier le chemin exact du dossier.
  2. `search_emails(folder="...", received_before="<date>", order_by="receivedDateTime asc")` (ou `list_emails(..., include_body=False)`).
  3. Optionnel : `batch_get_emails(email_ids=[...])` si vérification du corps complet requise.
  4. `batch_trash_emails(email_ids=[...])`.
- **Téléchargement OneDrive & Pièces Jointes (`get_file`, `get_attachment`)** :
  - Les fichiers téléchargés via `get_file(file_id="...")` et `get_attachment(email_id="...", attachment_id="...")` sont automatiquement ingérés dans le Registre Unifié (`query_registry`) et retournent directement leur `file_id` ECHO (8 caractères hexadécimaux). `download_path` et `save_path` sont optionnels (seul un nom de fichier peut être suggéré).
- **Autres Capacités & Support Universel MSA / Entra ID** : Agenda (`list_events`, `search_events`, `create_event`, `respond_event`), OneDrive (`list_files`, `search_files`, `create_file`, `update_file`, `delete_file` — Le Modèle DOIT utiliser `upload_file_to_drive(service="microsoft_365", ...)` pour pousser tout fichier local ECHO vers OneDrive, création et mise à jour via `overwrite_file_id`) et recherche transversale (`unified_search`). `unified_search`, `search_files` et `search_events` fonctionnent nativement sur comptes personnels MSA (`@live.fr`/`@outlook.com`) comme Entra ID. Le scope délégué optionnel `Contacts.ReadWrite` est requis sur l'application Azure si l'accès à `list_contacts`/`search_contacts` est utilisé.

### 3.2 Google Workspace (`google_workspace`)
- **Configuration Vault & OAuth2** : Clés requises dans **`Espace de travail → Coffre & Identité → Google Workspace MCP (Résident)`** : `USER_GOOGLE_EMAIL`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REFRESH_TOKEN` (si `user_google_email` est omis dans les arguments d'un outil, il est auto-injecté depuis `USER_GOOGLE_EMAIL`). Pour la création/régénération OAuth2 (Google Auth Platform, statut *"In production"*, 12 APIs GCP, scopes complets, interrupteur Apps Script `usersettings` et restriction Google Workspace pour Google Chat), Le Modèle **DOIT** consulter `tool_advisor(target_tools="mcp_connectors_setup")`.
- **Syntaxe de Recherche Gmail & Drive** :
  - Gmail (`q`) : Syntaxe native Google (ex: `q="from:recrutement@societe.com has:attachment after:2026/01/01"`).
  - Drive : Opérateurs standard Google Drive (`name contains 'CV' and mimeType = 'application/pdf'`).
- **Téléchargements Drive & Pièces Jointes (`get_drive_file_download_url`, `get_gmail_attachment_content`, `download_chat_attachment`)** :
  - Tout fichier téléchargé est automatiquement ingéré dans le Registre Unifié (`query_registry`) et retourne son `file_id` ECHO (8 caractères hexadécimaux).
- **Carnet d'Adresses & Contacts Google (`list_contacts`, `list_contact_groups`, `get_contact`, `get_contact_group`, `manage_contact`, `manage_contact_group`, `manage_contacts_batch`)** :
  - **Consultation & Sauvegarde (Lecture Seule — À PRIVILÉGIER pour tout export ou inventaire)** :
    - `list_contacts` : Rapatrie la liste des contacts (`max_results`: int optionnel, défaut `100` ; `name_filter`: str optionnel ; `user_google_email`: str optionnel). Outil indispensable et prioritaire pour toute sauvegarde, export ou exploration des contacts.
    - `list_contact_groups` : Rapatrie les libellés et groupes de contacts (`user_google_email`: str optionnel).
    - `get_contact` : Détails d'un contact via son `contact_id` ou `resource_name` (`"people/c..."`).
    - `get_contact_group` : Détails d'un groupe via `group_id` ou `resource_name` (`"contactGroups/..."`).
  - **Mutation & Écriture (Création, Modification, Suppression)** :
    - **RÈGLE CRITIQUE D'APPEL** : Les outils `manage_*` exigent **STRICTEMENT** le paramètre racine `action` (`"create"`, `"update"`, `"delete"`). Il est **ABSOLUMENT INTERDIT** d'appeler un outil `manage_*` pour lire ou exporter des contacts (Le Modèle DOIT utiliser impérativement `list_contacts`).
    - `manage_contact` : `action="create"` (avec `given_name`, `family_name`, `email`, `phone`), `action="update"` (avec `contact_id` et champs modifiés), ou `action="delete"` (`contact_id`).
    - `manage_contact_group` : `action="create"` (avec `name`), `action="update"` (avec `group_id`, `name`), `action="delete"` (`group_id`), ou `action="modify_members"` (avec `group_id`, `resource_names_to_add`/`resource_names_to_remove`).
    - `manage_contacts_batch` : Opérations par lots avec `action="create"` (`contacts=[...]`), `action="update"` (`updates=[...]`), ou `action="delete"` (`contact_ids=[...]`).
- **Outils Disponibles (12 services `workspace-mcp==2.10.0`)** : Gmail (messages, fils, pièces jointes, libellés, filtres), Drive (`search_drive_files`, `list_drive_items`, `get_drive_file_content`, `get_drive_file_download_url`, `create_drive_folder`, `create_drive_file`, `update_drive_file`, `import_to_google_doc`, `import_to_google_sheets`, `import_to_google_slides`, `manage_drive_access` — Le Modèle **DOIT** utiliser `upload_file_to_drive(service="google_workspace", ...)` avec `convert_to_native=True` optionnel pour pousser tout fichier local ECHO vers Google Drive), Calendar (`list_calendars`, `get_events`, `manage_event`, `manage_calendar`), Contacts (`list_contacts`, `list_contact_groups`, `get_contact`, `get_contact_group`, `manage_contact`, `manage_contact_group`, `manage_contacts_batch`), Docs (contenu, édition, commentaires), Sheets, Slides (`create_presentation`, `get_presentation`, `batch_update_presentation`, `render_page_to_image`), Tasks, Chat (`list_spaces`, `get_messages`, `send_message`, `search_messages`, `download_chat_attachment` — comptes Google Workspace uniquement), Forms (`create_form`, `get_form`, `list_form_responses`, `batch_update_form`), Apps Script (`get_script_project`, `manage_script_project`, `manage_script_content`, `run_script_function`, `manage_script_trigger`), Custom Search (`search_custom` optionnel — préférer `search_web` natif).

### 3.3 Agrégateur d'Emploi (`jobs_omnisearch`)
- **Outils disponibles** : `search_jobs` et `get_job_details`.
- **Arguments Clés (`search_jobs`)** :
  - `sources` : `["all"]` (`"linkedin"`, `"apec"`, `"francetravail"`, `"wttj"` en parallèle) ou sous-ensemble (ex: `["linkedin", "wttj", "francetravail"]`).
  - `keywords` : Intitulé de poste, technologies.
  - `location` : Localisation (ex: `"Paris"`, `"Lyon"`, `"Télétravail"`).
  - `seniority` : `"internship"|"entry"|"associate"|"mid_senior"|"director"|"executive"|"executive_search"`.
  - `limit` : Résultats max par source (défaut `10`).
- **Identifiants Optionnels (Coffre — `Emplois & Carrières (Omnisearch)` → `Clés optionnelles`)** : `APEC_DATADOME_COOKIE` (cookie `datadome`), `FRANCE_TRAVAIL_CLIENT_ID` / `FRANCE_TRAVAIL_CLIENT_SECRET`, `WTTJ_ALGOLIA_API_KEY` (LinkedIn, APEC et WTTJ fonctionnent en Open Data sans clé).

### 3.4 Recherche Scientifique & Indicateurs Macro (`academic`)
- **Connecteur Open Data natif** : `academic` fonctionne nativement en Open Data pur sans aucune entrée dans le Coffre (`list_identities_services` le retourne avec `auth_required: false`, sans carte dédiée dans **`Espace de travail → Coffre & Identité`**). Le Modèle DOIT appeler directement `list_mcp_functions` / `call_mcp_function` avec `service="academic"`.
- **Outils disponibles** :
  - `search_academic_papers(query, domain="computer_science")` : Interroge **arXiv et Semantic Scholar** en Open Data pur sans clé API. Le Modèle DOIT formuler des requêtes conceptuelles en anglais (ex: `"retrieval augmented generation memory consolidation"`).
  - `get_macro_indicators(country_code)` : Récupère les indicateurs macroéconomiques depuis World Bank.

### 3.5 Entreprises & Annonces Légales (`corporate`)
- **Outils disponibles** :
  - `search_french_company(query)` : Recherche d'entreprises françaises (API Recherche d'Entreprises en Open Data sans clé : SIREN, SIRET, dénomination, dirigeants).
  - `check_bodacc_announcements(siren)` : Consultation des annonces légales BODACC (API officielle Open Data BODACC sans clé) pour un numéro SIREN donné.
- **Identifiants Optionnels (Coffre — `Corporate (Entreprises & BODACC)` → `Clés optionnelles`)** : `pappers_key` et `sirene_key` pour l'enrichissement (avec repli automatique Open Data).

---

## 4. CLIENT HTTP UNIVERSEL (`call_api`)
- Signature : `call_api(url, method="GET", headers=None, body=None)` (`timeout=15s`).
- Exécute une requête HTTP/REST directe (`"GET"`, `"POST"`, `"PUT"`, `"DELETE"`, `"PATCH"`, `"HEAD"`, `"OPTIONS"`) vers une **URL externe publique HTTP/HTTPS uniquement (adresses locales, privées et services internes bloqués)**.
- `headers` / `body` : Dictionnaires JSON optionnels.
- **INTERDICTION STRICTE** : Il est **ABSOLUMENT INTERDIT** d'utiliser `call_api` pour interroger un serveur MCP (Le Modèle DOIT utiliser exclusivement `list_mcp_functions` et `call_mcp_function`).
- **Garde Anti-OOM, Erreurs HTTP & Délestage** : Garde anti-OOM physique plafonnée à **5 Mo** (`5 242 880` caractères) ; au-delà de **32 768 caractères**, Le Système déleste automatiquement la sortie dans `tools_output/` (lisible par pagination via `read_tool_output`). Tout code HTTP `>= 400` retourne `status="error"` avec `error_code="http_<status>"`. Pour traiter ou filtrer un flux binaire ou supérieur à 5 Mo, Le Modèle DOIT déléguer l'appel à `manage_sandbox`.
