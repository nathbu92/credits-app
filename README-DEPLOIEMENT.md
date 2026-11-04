# Déploiement — Bug Report API

Architecture : GitHub Pages → Tailscale Funnel HTTPS :8443 → Gunicorn/Flask sur 127.0.0.1:5200 → GitHub REST API.

SQLite est utilisé uniquement pour journaliser les erreurs GitHub. Les signalements réussis ne sont jamais enregistrés.

## 0. Important : token GitHub

Le token présent dans l'ancien HTML a été révoqué selon ta confirmation. Ne le réutilise pas.
Crée un nouveau fine-grained token limité au dépôt `PierideApp/Pieride`, permission Repository `Issues: Read and write` (Metadata en lecture seule). Le token reste exclusivement dans `/home/nath/bug-report-server/.env`.

## 1. Copier les fichiers sur le serveur

Copie le dossier `server/` dans `/home/nath/bug-report-server/`.
Le HTML `frontend/bug-report.html` est à publier sur GitHub Pages.

## 2. Installer l'environnement Python

Sur Ubuntu 22.04 :

```bash
sudo apt update
sudo apt install -y python3-venv
sudo mkdir -p /home/nath/bug-report-server
sudo chown -R nath:nath /home/nath/bug-report-server
cd /home/nath/bug-report-server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p data
chmod 700 data
cp .env.example .env
nano .env
chmod 600 .env
```

Dans `.env`, renseigne le nouveau token et vérifie `ALLOWED_ORIGINS`.
L'origine doit être exactement l'origine du site GitHub Pages, par exemple `https://bunath.github.io` (sans chemin, sans slash final). Si la page est publiée sur un autre domaine, remplace-la.

## 3. Installer le service systemd

```bash
sudo cp bug-report-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bug-report-api
sudo systemctl status bug-report-api --no-pager
```

Vérifie localement :

```bash
curl -i http://127.0.0.1:5200/api/health
```

La réponse attendue contient `{"status":"ok","service":"bug-report-api"}`.

## 4. Exposer le service avec Funnel

Le port public 8443 est choisi pour ne pas modifier le Funnel existant sur 443 et ne pas toucher aux services `presence-api` / `credits-server`.

```bash
sudo tailscale funnel --bg --https=8443 http://127.0.0.1:5200
tailscale funnel status
```

L'URL de santé publique attendue :

`https://nath.tailffd3b0.ts.net:8443/api/health`

Si Tailscale indique que le port 8443 n'est pas disponible ou qu'une configuration existante l'utilise, ne lance pas de `funnel reset` : vérifie `tailscale funnel status` et choisis un port Funnel libre parmi les ports pris en charge.

## 5. Vérifier les logs

```bash
sudo journalctl -u bug-report-api -f
```

Les erreurs GitHub sont aussi écrites dans SQLite :

```bash
sqlite3 /home/nath/bug-report-server/data/errors.sqlite3 \
  'SELECT created_at, request_id, stage, http_status, message FROM api_errors ORDER BY id DESC LIMIT 20;'
```

Aucun titre, description, contact, IP ou contenu de signalement n'est stocké. Les journaux systemd ne contiennent pas le corps des requêtes.

## 6. Tests

Depuis le serveur :

```bash
curl -i http://127.0.0.1:5200/api/health
```

Depuis un navigateur, ouvre l'URL de santé publique ci-dessus. Ensuite, envoie un vrai signalement de test depuis la page GitHub Pages et ferme/supprime l'issue de test.

## Routes

- `GET /api/health` : santé du service.
- `POST /api/bugs` : création d'une issue.
- `OPTIONS /api/bugs` : pré-vol CORS.

Le dépôt est fixé côté serveur (`PierideApp/Pieride`) : le navigateur ne peut pas choisir le dépôt, le titre reçoit le préfixe `[Bug]`, et aucun token n'est envoyé au navigateur.

## Notes de sécurité

- Le serveur écoute uniquement sur `127.0.0.1:5200`, pas sur le réseau local.
- Funnel est le seul accès public.
- CORS est limité à l'origine configurée ; CORS n'est pas une authentification, donc la validation et la limite de débit restent côté serveur.
- Limite mémoire : 5 requêtes/minute/IP. Elle repart à zéro au redémarrage et n'est pas partagée entre workers ; pour un trafic plus important, passer à un limiteur partagé. Ce projet reste volontairement léger.
- Le journal SQLite ne conserve que les erreurs de l'appel GitHub.
