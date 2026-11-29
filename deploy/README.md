# VIP – server

The voice app, its backend and the status page run on the same server as Gym Grébovka, Montessori and the other
projects (`46.225.215.2`), next to them but separate: own Linux users, folders, certificate, service and GitHub
deploy key. It uses the base that Grebovka's `server/bootstrap.sh` set up (nginx, certbot, firewall, fail2ban,
SSH hardening) and never changes it. Same pipeline as MontessoriSP.

| | |
|---|---|
| App | https://avelios-penguins.gymgrebovka.cz (not indexed by search engines) |
| Status page | https://avelios-penguins.gymgrebovka.cz/status/ |
| GitHub | https://github.com/ff150/HackaTUM_2026 |
| DNS | nothing to add: `*.gymgrebovka.cz` already points at the server |
| Ports | 8096 = VIP backend (127.0.0.1 only). Taken by others: 8090–8095 |
| Files | `/opt/avelios/current` → the live release (`web/` app + `web/status/`, `backend/`, `cases/`, `REVISION`); last 8 kept |
| Python | `/opt/avelios/venv` → `venvs/<hash of requirements.txt>` (rebuilt only when requirements change) |
| Backend | systemd `avelios-api` as user `avelios-api`, one worker; logs: `journalctl -u avelios-api`, sessions: `/var/lib/avelios/logs/*.jsonl` |
| Settings | `/etc/avelios/site.env`, `/etc/avelios/app.env` (from git), `/etc/avelios/secrets.env` (**server only**: OpenAI key, access code) |
| nginx | `sites-available/avelios`, `snippets/avelios-headers.conf`, `snippets/avelios-proxy.conf` |
| Certificate | `/etc/letsencrypt/live/avelios/` |
| GitHub deploy user | `avelios-deploy` (can only upload files and run `deploy.sh`) |

## Who can change what

- **GitHub (every push to `main`)** runs the checks (backend + frontend tests, shell scripts, nginx config) and
  deploys the app, the backend code and the case files. Its key can do exactly two things (`ssh-gate.sh`): upload
  files into `~/incoming` and run `deploy.sh`, which builds the Python environment if needed, switches to the new
  release, restarts the backend, checks everything through nginx and rolls back if a check fails.
- **You as admin (`bootstrap.sh`)** set up nginx, systemd, SSH, the backend settings (`app.env`) and the deploy
  scripts. If a deploy prints `NOTE: the server setup in git changed`, run bootstrap again.
- **Secrets** (`/etc/avelios/secrets.env`) only by hand on the server.

## Safety on a public server

- `app.env` sets `REQUIRE_ACCESS_CODE=1`: no session can start until `ACCESS_CODE` is set in `secrets.env`, so adding
  the OpenAI key never opens it to the internet. Everyone starting a session types the code once.
- Controller mode only (`ALLOWED_MODES=controller`): baseline mode would send the whole case to the browser.
- nginx limits session starts to 10 per minute per address; the browser hangs up after 20 minutes or 4 idle minutes.
- The backend listens on 127.0.0.1 only, runs as its own user with a read-only system, and can write only its log folder.

## First setup (or after deploy/ changed)

1. Copy the `deploy` folder to the server (PowerShell, in the `HackaTUM_2026` repo folder):

   ```powershell
   tar -czf $env:TEMP\avelios-deploy.tar.gz deploy
   pscp -i C:\path\to\your_key.ppk $env:TEMP\avelios-deploy.tar.gz frantisek@46.225.215.2:/tmp/
   ```

   Log in with PuTTY, **keep a second PuTTY window open** (the script may change the SSH settings) and run:

   ```bash
   rm -rf ~/avelios-deploy && mkdir ~/avelios-deploy && tar xzf /tmp/avelios-deploy.tar.gz -C ~/avelios-deploy --strip-components=1
   sudo bash ~/avelios-deploy/bootstrap.sh
   ```

   The first time it prints three values, only once (a re-run keeps the existing key and prints nothing).

2. Only the first time: GitHub → **ff150/HackaTUM_2026** → Settings → Secrets and variables → Actions:
   `DEPLOY_HOST`, `DEPLOY_KNOWN_HOSTS` (**one line**: IP, `ssh-ed25519`, key – if the terminal wrapped it, join
   it back), `AVELIOS_DEPLOY_KEY` (from the bootstrap output). Keep two-factor sign-in on for everyone who can push to `main`.

3. Deploy: push to `main`, or GitHub → **Actions** → **Checks and deploy** → **Run workflow** (branch `main`).

4. When the OpenAI key arrives:

   ```bash
   sudo nano /etc/avelios/secrets.env      # OPENAI_API_KEY=… and ACCESS_CODE=…
   sudo systemctl restart avelios-api
   ```

## Every day

| Task | How |
|---|---|
| Update the app, backend or cases | push to `main` (live in ~3 minutes) |
| Update the status page | edit `overview/index.html` → push. Keep it self-contained: no scripts or external files (its CSP blocks them, the check fails). |
| Backend log | `journalctl -u avelios-api -f` |
| Session logs + report | `ls /var/lib/avelios/logs`; `cd /opt/avelios/current/backend && sudo -u avelios-api LOG_DIR=/var/lib/avelios/logs /opt/avelios/venv/bin/python -m app.report --last 5` |
| Change the key or the access code | `sudo nano /etc/avelios/secrets.env` → `sudo systemctl restart avelios-api` |
| Roll back by hand | `ls /opt/avelios/releases`, then `sudo ln -sfn /opt/avelios/releases/<older> /opt/avelios/current && sudo systemctl restart avelios-api` |
| Changes in `deploy/` | copy the folder again and run `bootstrap.sh` (step 1) |

## Answer engine (approved answers: Margaret's and Daniel's banks)

Every push ships the banks (`backend/vector-retrival/data/cases/*.json`), the fact maps and the engine source. `app.env` switches the engine on (`ANSWER_ENGINE=1`, store and models under `/var/lib/avelios/engine`, outside the read-only release folders). Until the one-time admin step below has run, the engine cannot start and every question goes to the Realtime model (the log says so at startup).

Admin, once (not yet run on this server):

1. Apply `app.env` and the systemd unit (`ReadWritePaths` now includes the engine folder): copy `deploy/` and run `bootstrap.sh` as in *First setup*.
2. `sudo bash /opt/avelios/current/deploy/engine-setup.sh` – installs `requirements-engine.txt` into the venv, downloads the gate model (and, on the first ingest, the embedding models) into `/var/lib/avelios/engine`, stops the backend, ingests every bank into the store, starts it and shows the `answer engine ready: … bank(s)` log line (~1 minute, needs internet).

Run step 2 again after every push that changes a bank, and after `requirements.txt` changes (that builds a new venv without the engine packages). Startup now also loads the models: if a deploy ever rolls back at the health check, look at `journalctl -u avelios-api` first.
