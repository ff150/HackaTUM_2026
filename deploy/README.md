# VIP status page – server

The status page (`overview/`) runs on the same server as Gym Grébovka, Montessori and the other projects
(`46.225.215.2`), next to them but separate: its own Linux user, folders, certificate and GitHub deploy key.
It uses the base that Grebovka's `server/bootstrap.sh` set up (nginx, certbot, firewall, fail2ban, SSH hardening)
and never changes it. Same pipeline as MontessoriSP, minus everything a static page doesn't need
(no service, no port, no database).

| | |
|---|---|
| Page | https://avelios-penguins.gymgrebovka.cz (not indexed by search engines) |
| GitHub | https://github.com/ff150/HackaTUM_2026 |
| DNS | nothing to add: `*.gymgrebovka.cz` already points at the server |
| Files | `/opt/avelios/` (`current` → the live release with `site/`, `REVISION`; the last 8 releases kept) |
| Settings | `/etc/avelios/site.env` (from git) |
| nginx | `sites-available/avelios`, `snippets/avelios-headers.conf` |
| Certificate | `/etc/letsencrypt/live/avelios/` |
| GitHub deploy user | `avelios-deploy` (can only upload files and run `deploy.sh`) |

## Who can change what

- **GitHub (every push to `main`)** runs the checks (backend + frontend tests, shell scripts, nginx config)
  and deploys the page. Its key can do exactly two things (`ssh-gate.sh`): upload files into `~/incoming`
  and run `deploy.sh`, which switches to the new release, checks it and rolls back if the checks fail.
- **You as admin (`bootstrap.sh`)** set up nginx, SSH and the deploy scripts. If a deploy prints
  `NOTE: the server setup in git changed`, run bootstrap again.

## First setup

0. Merge the branch into `main` on GitHub (or push to `main`). The first **Actions** run passes the checks and
   fails the deploy with "Missing secrets" – fine, the secrets come in step 2.

1. Copy the `deploy` folder to the server (PowerShell, in the `HackaTUM_2026` repo folder):

   ```powershell
   tar -czf $env:TEMP\avelios-deploy.tar.gz deploy
   pscp -i C:\path\to\your_key.ppk $env:TEMP\avelios-deploy.tar.gz frantisek@46.225.215.2:/tmp/
   ```

   Log in with PuTTY, **keep a second PuTTY window open** (the script changes the SSH settings) and run:

   ```bash
   rm -rf ~/avelios-deploy && mkdir ~/avelios-deploy && tar xzf /tmp/avelios-deploy.tar.gz -C ~/avelios-deploy --strip-components=1
   sudo bash ~/avelios-deploy/bootstrap.sh
   ```

   At the end it prints three values, only once.

2. GitHub → **ff150/HackaTUM_2026** → Settings → Secrets and variables → Actions → New repository secret:
   `DEPLOY_HOST`, `DEPLOY_KNOWN_HOSTS`, `AVELIOS_DEPLOY_KEY` (from the bootstrap output).
   `DEPLOY_HOST` and `DEPLOY_KNOWN_HOSTS` are the same as for the other projects, but secrets are per repository.
   Anyone who can push to `main` deploys to the server: keep two-factor sign-in on for everyone in the repo.

3. First deploy: GitHub → **Actions** → **Checks and deploy** → **Run workflow** (branch `main`), or the next push.
   Then open https://avelios-penguins.gymgrebovka.cz.

## Every day

| Task | How |
|---|---|
| Update the page | edit `overview/index.html` → push to `main` (live in ~2 minutes). Keep it self-contained: no scripts, no external CSS/JS/fonts (the server's CSP blocks them, the check fails). |
| Roll back by hand | on the server: `ls /opt/avelios/releases`, then `sudo ln -sfn /opt/avelios/releases/<older> /opt/avelios/current` |
| Changes in `deploy/` | copy the folder again and run `bootstrap.sh` (step 1) |

## Later: the app itself

The voice app (FastAPI backend + React frontend) isn't deployed yet. Planned for M2 on the same pipeline:
the frontend build next to this page, the backend as a systemd service on port 8096 behind nginx, the OpenAI key in
`/etc/avelios/secrets.env` (server only), one uvicorn worker (see `docs/m1-controller.md`), and `ACCESS_CODE` set.
