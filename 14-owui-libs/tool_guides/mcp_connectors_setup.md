---
domain_id: mcp_connectors_setup
version: 6.43.3.1
updated_at: 2026-12-10
name: Configuration et Authentification des Connecteurs MCP (OAuth2, Clés API & Serveurs Externes)
description: Procédures pas-à-pas pour configurer les connecteurs MCP dans le Coffre & Identité (Google Workspace OAuth2 / 12 APIs GCP / scopes workspace-mcp 2.10.0, Microsoft 365 Entra ID / Device Flow, Jobs Omnisearch, Corporate, Academic, Remote MCP et Stdio MCP).
tools: []
keywords: [mcp_setup, setup_guide, oauth, oauthplayground, gcp, google_auth_platform, google_workspace, apps_script, google_chat, google_forms, custom_search, refresh_token, scopes, entra_id, azure, device_flow, microsoft_365, francetravail, pappers, sirene, remote_mcp, stdio_mcp]
---

# Configuration des Connecteurs MCP

## 1. Posture MPSI (Coffre & Identité)

- Le Modèle **PEUT** fournir dans le chat les paramètres publics de configuration (noms de champs, scopes OAuth2, commandes `npx`/`uvx`, `args`, `Client ID` ou `Tenant ID` Azure).
- Il est **ABSOLUMENT INTERDIT** au Modèle de demander et à L'Utilisateur de saisir un secret (`Client Secret`, `Refresh Token`, clé API, cookie, en-tête d'authentification) dans le chat.
- L'Utilisateur **DOIT** consigner et modifier tout identifiant ou secret dans **`Espace de travail → Coffre & Identité`**. En mode **`Modifier`**, tout champ secret laissé vide est préservé intact côté coffre.

## 2. Google Workspace (`google_workspace` — `workspace-mcp==2.10.0`)

### 2.1 Proscription locale
Il est **ABSOLUMENT INTERDIT** de proposer ou d'afficher une URL de redirection locale (ex. `http://localhost:8001/oauth2callback`). Le serveur `workspace-mcp` s'exécute dans le conteneur isolé `echo-mcp-broker`, inaccessible depuis le navigateur de L'Utilisateur.

### 2.2 Google Cloud Console → Google Auth Platform
1. **Branding** : Dans *Google Auth Platform → Branding*, renseigner le nom de l'application et l'adresse e-mail d'assistance.
2. **Audience** : Dans *Google Auth Platform → Audience*, sélectionner le type (*External*, *Internal* ou *Personal*), puis cliquer sur **`Publish App`** pour basculer le statut de *Testing* à **`In production`**. Sans ce basculement, Google invalide le `Refresh Token` tous les 7 jours avec l'erreur `invalid_grant`.
3. **Clients** : Dans *Google Auth Platform → Clients*, créer un ID client OAuth 2.0 de type **Application Web** (`Web application`) et déclarer l'URI de redirection autorisée exacte : `https://developers.google.com/oauthplayground`.

### 2.3 APIs GCP à activer (12 APIs)
- **Socle universel (`@gmail.com` et Google Workspace)** : activer dans *APIs & Services → Library* les 10 APIs suivantes : `Google Calendar API`, `Gmail API`, `Google Drive API`, `Google People API` (Contacts), `Google Sheets API`, `Google Docs API`, `Google Slides API`, `Google Tasks API`, `Google Forms API`, `Apps Script API`.
- **Prérequis utilisateur supplémentaire pour Apps Script** : L'Utilisateur **DOIT** également activer manuellement l'interrupteur **« Google Apps Script API »** dans `https://script.google.com/home/usersettings`.
- **Conditionnelle Google Workspace uniquement** : `Google Chat API` (réservée aux comptes Google Workspace dotés d'une configuration Chat App ; indisponible sur compte `@gmail.com` grand public).
- **Optionnelle** : `Custom Search API` (non requise dans ECHO car `search_web` est natif ; son usage direct via MCP exige les variables d'environnement `GOOGLE_PSE_API_KEY` et `GOOGLE_PSE_ENGINE_ID`).

### 2.4 Génération / Régénération du Refresh Token (`OAuth Playground`)
1. L'Utilisateur **DOIT** ouvrir `https://developers.google.com/oauthplayground`.
2. Ouvrir les paramètres (icône engrenage en haut à droite), cocher **`Use your own OAuth credentials`**, puis renseigner `OAuth Client ID` et `OAuth Client secret`.
3. Dans **`Step 1 - Select & authorize APIs` → `Input your own scopes`**, coller la chaîne exacte requise :
   - **Socle complet tous comptes (`@gmail.com` & Google Workspace)** :
     ```text
     openid https://www.googleapis.com/auth/userinfo.profile https://www.googleapis.com/auth/userinfo.email https://www.googleapis.com/auth/calendar https://www.googleapis.com/auth/drive https://www.googleapis.com/auth/gmail.modify https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.settings.basic https://www.googleapis.com/auth/contacts https://www.googleapis.com/auth/contacts.other.readonly https://www.googleapis.com/auth/spreadsheets https://www.googleapis.com/auth/documents https://www.googleapis.com/auth/presentations https://www.googleapis.com/auth/tasks https://www.googleapis.com/auth/forms.body https://www.googleapis.com/auth/forms.responses.readonly https://www.googleapis.com/auth/script.projects https://www.googleapis.com/auth/script.deployments https://www.googleapis.com/auth/script.processes https://www.googleapis.com/auth/script.metrics https://www.googleapis.com/auth/script.external_request https://www.googleapis.com/auth/script.scriptapp https://www.googleapis.com/auth/cse
     ```
   - **Bloc additionnel Google Chat (comptes Google Workspace uniquement — ne pas inclure sur `@gmail.com` personnel)** :
     ```text
     https://www.googleapis.com/auth/chat.messages https://www.googleapis.com/auth/chat.spaces https://www.googleapis.com/auth/chat.memberships.readonly
     ```
4. Cliquer sur **`Authorize APIs`** et valider l'accès avec le compte Google cible.
5. Dans **`Step 2 - Exchange authorization code for tokens`**, cliquer sur **`Exchange authorization code for tokens`** et copier la valeur de **`Refresh token`**.

### 2.5 Consignation Coffre & Diagnostic
- **Consignation** : Dans **`Espace de travail → Coffre & Identité`**, ouvrir **`Google Workspace MCP (Résident)`** et renseigner : `USER_GOOGLE_EMAIL`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REFRESH_TOKEN`.
- **Diagnostic d'erreur** :
  - **Scope manquant / autorisation partielle** : les autres services déjà autorisés restent opérationnels ; L'Utilisateur **DOIT** régénérer `GOOGLE_OAUTH_REFRESH_TOKEN` sur OAuth Playground avec l'ensemble des scopes requis et le mettre à jour dans le Coffre.
  - **Jeton expiré ou révoqué (`invalid_grant`)** : vérifier que le statut de publication dans *Google Auth Platform → Audience* est bien **`In production`**, puis régénérer `GOOGLE_OAUTH_REFRESH_TOKEN`.

## 3. Microsoft 365 (`microsoft_365` — `microsoft-mcp`)

1. **Enregistrement Entra ID** : Dans le portail *Microsoft Entra admin center* (`https://entra.microsoft.com`), accéder à *Microsoft Entra ID → App registrations → New registration* (comptes personnels et/ou organisation selon le besoin).
2. **Plateforme & Flux public** : Dans *Manage → Authentication → Add a platform → Mobile and desktop applications*, cocher `https://login.microsoftonline.com/common/oauth2/nativeclient`. Dans *Advanced settings*, basculer **`Allow public client flows = Yes`**, puis enregistrer.
3. **Permissions Graph** : Dans *API permissions → Add a permission → Microsoft Graph → Delegated permissions*, ajouter : `User.Read`, `offline_access`, `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadWrite`, `Files.ReadWrite.All`, `Contacts.ReadWrite`, `People.Read`.
4. **Consignation Coffre** : Dans **`Espace de travail → Coffre & Identité` → `Microsoft 365 MCP (Résident)`**, renseigner :
   - `MICROSOFT_MCP_CLIENT_ID` : Application (client) ID Azure.
   - `MICROSOFT_MCP_TENANT_ID` : `consumers` pour les comptes personnels (`@outlook`, `@hotmail`, `@live`), ou l'ID d'annuaire Entra ID pour un tenant d'organisation.
5. **Séquence Device Code Flow** : Une fois les clés consignées, Le Modèle **DOIT** appeler `authenticate_account`, restituer à L'Utilisateur `verification_uri` et `user_code`, attendre la validation par L'Utilisateur dans son navigateur, puis appeler `complete_authentication` avec `{}`.

## 4. Jobs Omnisearch (`jobs_omnisearch`)

LinkedIn, Welcome to the Jungle et APEC (via le flux France Travail) fonctionnent nativement en Open Data sans clé. Les clés optionnelles se consignent dans **`Emplois & Carrières (Omnisearch) → Clés optionnelles`** :
- `FRANCE_TRAVAIL_CLIENT_ID` et `FRANCE_TRAVAIL_CLIENT_SECRET` : obtenus sur `https://francetravail.io/` en créant une application associée au package `Offres d'emploi v2` (soumis aux conditions d'accès du portail).
- `WTTJ_ALGOLIA_API_KEY` : clé publique Algolia de repli en cas de rotation d'index WTTJ.
- `APEC_DATADOME_COOKIE` : valeur du cookie `datadome` issu d'`apec.fr` en cas de blocage anti-bot sur accès direct.

## 5. Corporate (`corporate`) & Academic (`academic`)

- **`corporate`** : fonctionne nativement en Open Data (recherche d'entreprises `api.gouv.fr` et annonces BODACC) sans clé. Les clés `pappers_key` et `sirene_key` sont optionnelles dans **`Corporate (Entreprises & BODACC) → Clés optionnelles`**.
- **`academic`** : opère en Open Data pur sans aucune carte dans le Coffre (`auth_required=false`).

## 6. Serveurs MCP Distants (`remote_mcp`)

Dans **`Espace de travail → Coffre & Identité` → `Serveurs MCP Distants (HTTP/SSE)`**, renseigner avec un alias de compte explicite :
- `description` : rôle fonctionnel du serveur.
- `url` : endpoint HTTP/HTTPS complet directement joignable depuis le conteneur `echo-mcp-broker`.
- `transport` : `sse` ou `streamable_http`.
- `headers` (optionnel) : couples Clé/Valeur d'authentification (chiffrés dans le Coffre).

## 7. Serveurs MCP à la demande (`stdio_mcp`)

Les serveurs Stdio s'exécutent de façon isolée dans le conteneur `echo-mcp-broker` sans accès au disque hôte Windows de L'Utilisateur. Dans **`Espace de travail → Coffre & Identité` → `Serveurs MCP à la demande (npx / uvx)`**, renseigner avec un alias de compte explicite :
- `description` : rôle fonctionnel du serveur.
- `command` : exécutable disponible dans le conteneur (`npx` Node 22 ou `uvx` Python).
- `args` : arguments CLI séparés par des espaces (analysés par `shlex.split`, sans crochets JSON).
- `env` (optionnel) : couples Clé/Valeur de variables d'environnement (chiffrés dans le Coffre).
