# 🛡️ `31-docker-socket-proxy/` — Mémoire Sémantique Locale

## 1. Rôle & Positionnement Architectural
`echo-socket-proxy` est le proxy HTTP/1.1 L7 *Deny-by-Default* placé devant `/var/run/docker.sock` pour `echo-admin-manager`.
Il remplace le montage direct du socket Docker dans `echo-admin-manager` afin d'éliminer l'exposition aux primitives d'évasion hôte (`/exec`, `/containers/create`, `/archive`, `DELETE`, `PUT`).

## 2. Cartographie des Fichiers
| Fichier | Version | Rôle |
|---|---|---|
| `docker_proxy.py` | `6.56.1.1` | Serveur HTTP/1.1 `asyncio` (stdlib pure), moteur de politique L7 déclaratif, résolution interne ID↔Nom et relais `Connection: close`. |
| `Dockerfile` | `6.56.1.1` | Image minimale dérivée de `echo-python-base:latest`, exposant le port `2375`. |

## 3. Politique L7 Deny-by-Default
- **Normalisation & Anti-Smuggling** : rejet `403` sur `..`, `%2e`/`%2f`/`%5c` (insensible à la casse), `\`, `//`, octets de contrôle et double encodage ; retrait du préfixe optionnel `/v\d+\.\d+`. Rejet `400` sur double `Content-Length` ou présence de `Transfer-Encoding` sur `POST`. Corps de requête borné à `1 MiB` (`413`).
- **Zéro `/exec`, zéro `/containers/create`, zéro hijacking** : `Connection: close` forcé dans les deux sens, en-têtes `Upgrade` et `Keep-Alive` supprimés.
- **Routes `GET` autorisées** :
  - `/_ping`, `/version`, `/containers/json`, `/system/df`
  - `/containers/{id}/json`, `/containers/{id}/stats`
  - `/containers/{id}/logs` — résolution interne `GET /containers/{id}/json` obligatoire ; autorisé uniquement si `Name.lstrip("/") == "bunkerweb"`.
- **Routes `POST` autorisées** :
  - `/images/prune`, `/build/prune`
  - `/containers/{id}/(start|stop|restart)` — résolution interne `GET /containers/{id}/json` obligatoire ; autorisé uniquement si `(name.startswith("echo-") or name == "bunkerweb" or name.startswith("bw-")) and name != "echo-socket-proxy"`.
- **Fail-Closed** : `404` si la résolution interne indique un conteneur inexistant, `502` si le daemon est en erreur, `403` JSON sur toute autre route ou conteneur hors périmètre.

## 4. Réseau & Durcissement Conteneur
- **Réseau isolé** : `echo-am-docker` (`10.20.70.0/24`, bridge `br-echo-docker`, flag Docker `--internal`), IP statique `10.20.70.31` (seul `echo-admin-manager` en `10.20.70.20` peut joindre TCP `2375` via Netfilter `ECHO-DOCKER`). Aucun attachement à `echo-network` ni sortie WAN.
- **Durcissement runtime** : `read_only: true`, `cap_drop: ["ALL"]`, `security_opt: ["no-new-privileges:true"]`, script monté en `:ro`.
- **Dépendances** : aucune bibliothèque tierce (Python stdlib uniquement). Connecteur upstream injectable (`upstream_connector`) pour tests d'intégration loopback sous Windows.
