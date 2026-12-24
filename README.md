# nextcloud-home

Nextcloud for a home: files, calendar, contacts, chat and video calls (Talk), notes and boards (Deck), on one machine, in Docker Compose. It is reachable on the home network and over a Tailscale network, and nowhere else. A nightly job copies the data, the config and a database dump to a NAS.

It is not the Nextcloud all-in-one image. That image wants a public domain and brings its own reverse proxy; this install has neither.

The repository also holds the two pieces that put this and other home services on names and make the DNS behind them redundant: `lan-proxy/` (Caddy with a wildcard HTTPS certificate, names instead of `host:port`) and `pihole-pair/` (a pair of Pi-hole machines with failover and a one-way sync). Each has its own README.

```
docker-compose.yml     the stack: MariaDB, Redis, Nextcloud (Apache), a cron container
.env.example           port, bind address, trusted hosts. No secrets.
scripts/
  init-secrets.sh      creates ./secrets, one random password per file
  post-install.sh      settings and the five apps, run once after the first start
lan-proxy/             Caddy as the front door: names and one wildcard HTTPS certificate (own README)
pihole-pair/           two Pi-hole v6 machines as one resolver: keepalived pattern, one-way sync (own README)
backup/
  nextcloud-backup.sh      the nightly job (runs as root)
  nextcloud-backup.service systemd unit for the job
  nextcloud-backup.timer   01:15 every night
  backup.env.example       where the NAS is, which key, how long to keep
```

## Design

| Piece | Choice | Why |
|---|---|---|
| Nextcloud | `nextcloud:35-apache`, pinned to the 35 line | The `stable` tag trails by one major; 35 has the longest support left. Minor updates arrive with `docker compose pull`. |
| Database | `mariadb:10.11` (LTS), `READ-COMMITTED` | The supported, well-tested pairing. |
| Cache and locks | `redis:7-alpine`, no password, no published port, no memory limit | Only containers of this stack can reach it. A password file does not work here: Nextcloud reads it at run time as the web user, and a mode-600 secret is unreadable to that user. A memory limit with an eviction policy could drop a file-lock key under pressure, so there is none; cache and lock keys expire on their own. |
| Background jobs | a second container runs `cron.php` | The "cron" mode, as Nextcloud recommends. |
| Port | host port `8380` (`NC_PORT`), plain HTTP | Pick any free high port. HTTPS and a name come from the reverse proxy in `lan-proxy/`; the port stays plain HTTP behind it. |
| Exposure | bound to all interfaces of the machine; no router port forward, no public DNS | The LAN interface and the Tailscale interface are the two ways in. This holds only while the machine has no other routable interface and the router forwards nothing to it. If that changes, bind to the specific addresses (`NC_BIND_ADDRESS`, one port mapping per address) or add a host firewall. |
| Secrets | files under `./secrets` (directory 700, files 600), passed in with compose secrets and the images' `*_FILE` variables | No password in the compose file, in `.env`, in the repo, or in a command line. |
| Data | bind mounts `./data`, `./html`, `./db` next to the compose file | Easy to find and to back up. |

Settings made by `scripts/post-install.sh`: `default_phone_region=DE` (change it for your country), the maintenance window for heavy jobs at 01:00 UTC, an empty skeleton directory (new users start with no demo files), background jobs in cron mode. Apps: Calendar, Contacts, Talk, Notes, Deck. Office and Collabora are not installed.

Talk runs without the high-performance backend. That is fine for chat and calls between two or three people on the same network; larger calls need the backend.

## Install

You need Docker with the Compose plugin, a free port, and a machine that has a LAN address and (for remote use) a Tailscale address.

```sh
git clone https://github.com/uncovertechtalent-git/nextcloud-home.git
cd nextcloud-home
cp .env.example .env            # edit: NC_PORT, NC_TRUSTED_DOMAINS
sh scripts/init-secrets.sh      # makes ./secrets
mkdir -p html data db
docker compose up -d            # the first start installs Nextcloud, about a minute
sh scripts/post-install.sh      # settings and apps
```

`NC_TRUSTED_DOMAINS` is a space-separated list: the LAN address of the machine, its Tailscale address, and its MagicDNS name if you use one. Nextcloud answers only to those names. It is read at the first install; later changes go through `occ`:

```sh
docker compose exec -u www-data app php occ config:system:set trusted_domains 4 --value=new-name
docker compose exec -u www-data app php occ config:system:get trusted_domains
```

Log in at `http://<lan-address>:8380` or `http://<tailscale-address>:8380` as `admin`. The first password is in `secrets/admin_password`. It only seeds the install: after you change it in the web interface, the file is out of date. Create a personal account and keep `admin` for administration.

`docker compose ps` should show all four services healthy. In the web interface, Administration settings, Overview lists what Nextcloud itself thinks is wrong. On the plain HTTP port it will report the missing HTTPS and HSTS, and in any case the missing Talk backend and the unset mail server; those are known.

### Behind a reverse proxy

`lan-proxy/` puts Caddy in front of this stack and serves it under a name with a real certificate. Nextcloud needs to be told three things, all in `.env` (the commented lines in `.env.example`), plus the name in `trusted_domains`:

```sh
NC_PROTOCOL=https
NC_OVERWRITE_HOST=nextcloud.lan.example.org
NC_OVERWRITE_CLI_URL=https://nextcloud.lan.example.org
NC_TRUSTED_PROXIES=<address of the proxy as Nextcloud sees it>
```

With Caddy on the same machine, Nextcloud sees the gateway of the compose network as the client: read it with `docker network inspect nextcloud_default` and check it again if you ever recreate the network. Then:

```sh
docker compose exec -u www-data app php occ config:system:set trusted_domains 4 --value=nextcloud.lan.example.org
docker compose up -d
```

Use the name from then on. The plain `http://<address>:<port>` still answers, but Nextcloud now writes `https://<name>` links, so log in through the name (and point sync clients at it).

### Update

Take a backup first (`systemctl start nextcloud-backup.service`), then:

```sh
docker compose pull && docker compose up -d
```

Nextcloud upgrades one major version at a time. To move from 35 to 36, change the tag in `docker-compose.yml` once 36 is out and has run its first patch releases.

## Backup

### What is backed up, and where it goes

`backup/nextcloud-backup.sh` runs as root every night at 01:15 (the timer adds up to five minutes of random delay). It logs in to the NAS over ssh and writes under one folder there (`NAS_DIR`), which only root can read:

```
data/<generation>/<stamp>-a.tar, <stamp>-b.tar   user files
config/config-<stamp>.tar                        html/config, custom_apps, themes, secrets, .env, docker-compose.yml, every *.compose.yml
db/nextcloud-<stamp>.sql.gz                      database dump
LAST_OK                                          stamp of the last run that finished
```

A run takes these steps:

1. Data, pass 1, while Nextcloud runs. This is the bulk of the transfer.
2. Config archive.
3. Maintenance mode on.
4. Data, pass 2: only what changed during pass 1. Short.
5. Database dump (`mariadb-dump --single-transaction`), compressed and checked with `gzip -t`.
6. Maintenance mode off, `LAST_OK` written, old backups removed.

In steps 3 to 6 Nextcloud answers with its maintenance page. Pass 2 still has to walk the whole data tree to find what changed, so this window grows with the number of files, not only with the amount of change; with a small data directory it is a few seconds. If anything fails after step 3, the script's exit handler turns maintenance mode off again. If the machine dies in that window, a marker file in the state directory tells the next run to turn it off before it starts.

The data archives are GNU tar incremental. The first run of a week (Sundays, or whenever the state is missing) starts a new generation with a full archive; every later archive holds what changed since the one before. The incremental state is kept on the Nextcloud machine in `/var/lib/nextcloud-backup`; if it is lost, the next run simply starts a new full generation. Preview images are not backed up (Nextcloud rebuilds them). `secrets/admin_password` is not backed up either (see Install).

Every upload is checked: the byte count that tar reports must equal the size of the file on the NAS, or the run fails and the file is not renamed into place. A run takes the lock `/run/lock/nextcloud-backup.lock`, so two runs never overlap.

A run that dies leaves `*.partial` files and, if it was a first full run, a generation folder without its full archive. Neither is ever used: the next run deletes `*.partial` files older than a day and removes generation folders that have no full archive, and a generation whose full archive has gone missing is replaced by a new one.

Retention: the newest 28 database dumps and config archives (`KEEP`), and the newest 4 generations of data archives (`KEEP_GENERATIONS`). Besides the leftovers above, the script deletes only names that match its own stamp pattern (`YYYY-MM-DD_HHMMSS`) inside `NAS_DIR`.

The config archive contains `config.php` and the database passwords, in every retained night. That is what makes a restore possible, and it is why `NAS_DIR` is mode 700 and owned by root. Keep it that way: never publish `NAS_DIR` or a folder above it through SMB, NFS or a sync service to other users, and check it after NAS updates with `sudo ls -ld <NAS_DIR>` on the NAS.

### Why tar over ssh and not rsync

Synology's `rsync` refuses to act as the receiving side (`rsync service is no running`, code 43) while the "rsync service" in DSM is switched off, even over ssh. Switching it on is a change to the NAS's file services that this setup does not need: tar over ssh needs only ssh and `sudo` on the NAS. With the service on, an rsync version with hard-linked snapshots (`--link-dest`) would be possible and cheaper per night once the data is large. That version was written first and could not be tested against the NAS, so it is not in the repository.

### Install the job

On the Nextcloud machine, as a user with sudo:

```sh
sudo install -d /etc/nextcloud-home
sudo install -m 600 backup/backup.env.example /etc/nextcloud-home/backup.env   # then edit it
sudo install -m 755 backup/nextcloud-backup.sh /usr/local/sbin/nextcloud-backup
sudo install -m 644 backup/nextcloud-backup.service backup/nextcloud-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

`backup.env` names the NAS user and address, the folder on the NAS, the private key and the `known_hosts` file. Log in to the NAS once by hand with that key so the host key is in `known_hosts`; the job refuses unknown hosts.

By default the NAS user needs passwordless `sudo`, and the files are written as root. That means the key in `backup.env` is a root login on the NAS: if the Nextcloud machine is compromised, so is the NAS. The safer set-up is a dedicated NAS user that owns `NAS_DIR` (mode 700), has no `sudo` and has its own key; set `NAS_SUDO=` (empty) in `backup.env` and the job runs without `sudo`. Use the same setting for the restore (the `SUDO` line below).

Run it once by hand and look at the result before you arm the timer:

```sh
sudo systemctl start nextcloud-backup.service
sudo journalctl -u nextcloud-backup.service -n 30 -o cat      # ends with "done <stamp>"
sudo systemctl enable --now nextcloud-backup.timer
systemctl list-timers nextcloud-backup.timer
```

On the NAS, check that the archives list (`sudo tar -tf <file> | head`), that the dump unpacks (`sudo gzip -t <file>`) and that `LAST_OK` holds the stamp of your run. Then do the restore below once into a scratch folder, before you rely on the backup.

### Watch it

Nothing in this repo alerts when the job stops. `LAST_OK` on the NAS and `systemctl list-timers` are the two places to look; an alert on the age of `LAST_OK` is the missing piece, and a dead backup job is easy to miss for months.

## Restore

The order matters: configuration first, then the data, then the database, then the containers. Do it as root on the machine that will run Nextcloud, which can be a new machine. A restore point is one stamp: the database dump `nextcloud-<stamp>.sql.gz`, the config archive of that stamp, and the data archives of its generation up to `<stamp>-b.tar`. The commands below take the stamp of the last run that finished (`LAST_OK`); only finished runs are in `LAST_OK`, so half-written files are never picked.

```sh
# Settings for reaching the NAS. On a new machine, recreate /etc/nextcloud-home/backup.env
# from backup/backup.env.example first.
. /etc/nextcloud-home/backup.env
SUDO=${NAS_SUDO-sudo}                          # empty if the NAS user needs no sudo
nas() { ssh -n -i "$SSH_KEY" -o UserKnownHostsFile="$KNOWN_HOSTS" "$NAS_TARGET" "$@"; }

STACK=/path/to/stack            # the folder that will hold docker-compose.yml, data/, db/ ...
mkdir -p "$STACK/scripts" && cd "$STACK"

stamp=$(nas "$SUDO cat $NAS_DIR/LAST_OK")     # for an earlier restore point use a stamp from db/ instead
gen=$(nas "$SUDO find $NAS_DIR/data -name '$stamp-b.tar'" | sed 's#/[^/]*$##; s#.*/##')
echo "restoring stamp $stamp from generation $gen"
```

1. **Compose files.** Copy `docker-compose.yml` and `scripts/init-secrets.sh` from this repository into `$STACK` (the config archive also holds the compose file).

2. **Config.** Restores `html/config`, `html/custom_apps`, `html/themes`, `secrets/`, `.env`, `docker-compose.yml` and every `*.compose.yml` that was beside it. An archive made by an older version of the script may lack some of them: copy any file that `COMPOSE_FILE` in the restored `.env` names and that is not there from this repository. The backup leaves out the admin password file; `init-secrets.sh` recreates exactly the missing file and keeps the others.

   ```sh
   nas "$SUDO cat $NAS_DIR/config/config-$stamp.tar" | tar -x --numeric-owner -C "$STACK"
   sh scripts/init-secrets.sh
   ```

3. **Data.** Apply the archives of the generation in name order, oldest first, up to and including `<stamp>-b.tar`. `--listed-incremental=/dev/null` makes tar apply the deletions recorded in the incremental archives as well.

   ```sh
   for a in $(nas "$SUDO ls -1 $NAS_DIR/data/$gen" | grep '\.tar$' | sort | sed "/^$stamp-b\.tar\$/q"); do
     echo "apply $a"
     nas "$SUDO cat $NAS_DIR/data/$gen/$a" | tar -x --numeric-owner --listed-incremental=/dev/null -C "$STACK"
   done
   ```

4. **Database.** Start only the database, wait until it is healthy, load the dump.

   ```sh
   mkdir -p db html
   docker compose up -d db
   until [ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q db)")" = healthy ]; do sleep 3; done
   nas "$SUDO cat $NAS_DIR/db/nextcloud-$stamp.sql.gz" | gunzip |
     docker compose exec -T db sh -c 'MYSQL_PWD="$(cat /run/secrets/db_root_password)" exec mariadb -u root nextcloud'
   ```

5. **Containers.** The code in `html/` comes from the image, not from the backup.

   ```sh
   docker compose up -d
   ```

   The first start prints `Command "maintenance:install" is not defined` several times and the app container restarts once, after about two minutes. That is the image's installer finding an installation that already exists; the second start is clean. Then:

   ```sh
   docker compose exec -u www-data app php occ upgrade                        # needed if the image is a newer 35.x than the backup
   docker compose exec -u www-data app php occ maintenance:update:htaccess   # without it /login answers 404
   docker compose exec -u www-data app php occ maintenance:data-fingerprint  # tells sync clients the data went back in time
   ```

   Log in. If files were uploaded after the dump you used, `occ files:scan --all` brings the file index in line with the disk.

On 2026-11-11 the newest backup was restored with these commands into a second instance on the same machine (only the port in `.env` and the compose project name differed): same version, same users and apps, login with the live admin password worked, and the data matched the live copy except for the preview images. `occ upgrade` was run there and had nothing to do; restoring into a newer image than the backup was not tried.

To get a single file back without a full restore, extract just that path from the archives (`tar -x --listed-incremental=/dev/null -f <archive> data/<user>/files/<path>`), newest archive that contains it last.

## Single sign-on

Optional: log in through an OIDC provider with Nextcloud's `user_oidc` app. Written for Authentik; the provider side (a scope `nextcloud` with two claims, the client, which groups may use it) lives with the provider. Local logins stay: the login form is kept next to the provider's button, for the break-glass admin and for app-password users.

1. Provider: a confidential client with the redirect URI `https://<nextcloud name>/apps/user_oidc/code` and a scope `nextcloud` that sends
   - `nextcloud_uid`: the Nextcloud user id. Unique uids are off and `user_oidc` logs a user into an existing account of that id ("soft auto provision", on by default), so existing accounts keep their files. The provider must never send the id of an account that stays local (here `admin` and `agent`); the Authentik mapping returns no claims for those, and the login fails.
   - `nextcloud_groups`: Nextcloud group ids. Only groups matching `OIDC_GROUPS_REGEX` (default `^(admin|house|agents)$`) are added or removed on each login; every other group is left alone. A user in none of them cannot log in through the provider. With Authentik's group `admins` sent as `admin`, the provider decides who is a Nextcloud admin.
2. If the provider's name does not resolve inside the container (a reverse proxy on this machine), opt in to `oidc.compose.yml` in `.env` (`COMPOSE_FILE`, `NC_OIDC_HOST`, see `.env.example`) and recreate the app container: `docker compose up -d --no-deps app`.
3. Put the client secret in `secrets/oidc_client_secret` (mode 600), then run

   ```sh
   OIDC_DISCOVERY_URL=https://<provider>/application/o/nextcloud/.well-known/openid-configuration \
   OIDC_SECRET_FILE=secrets/oidc_client_secret scripts/oidc-provider.sh
   ```

   It installs `user_oidc`, sets `allow_local_remote_servers` (Nextcloud refuses requests to private addresses otherwise; this relaxes that guard for every feature, acceptable on a LAN-only instance), and creates or updates the provider. The secret reaches `occ` as an environment variable passed by name, never on a command line.

Off again: `occ user_oidc:provider:delete <name>`, or disable the app. Accounts created through the provider stay and can no longer log in until a password is set for them.

## Office

Optional: Nextcloud Office (the `richdocuments` app) edits docx, xlsx and pptx in the browser through a Collabora Online Development Edition (CODE) server, which `collabora.compose.yml` runs next to Nextcloud on `127.0.0.1:9980`.

1. A name for it on the proxy (`lan-proxy/sites.example/office.caddy`) and in DNS, set as `NC_OFFICE_HOST` in `.env`; add `collabora.compose.yml` to `COMPOSE_FILE` and start it: `docker compose up -d --no-deps collabora`.
2. `occ app:install richdocuments`, then `occ richdocuments:activate-config --wopi-url http://collabora:9980`. Nextcloud talks to CODE inside the compose network; browsers load the editor from `NC_OFFICE_HOST`, which CODE writes into its discovery file (`server_name`); CODE calls Nextcloud back on `NC_OVERWRITE_HOST`, mapped to this machine, and accepts documents from that host only (`aliasgroup1`).

CODE is the free development edition: fine for a household, with a notice in the editor above a handful of concurrent users. The image is pinned by digest; update it like the Nextcloud image, with a backup first.

## Client Push

Optional: the `notify_push` app tells desktop and phone clients about changes and Talk messages at once instead of letting them poll. `notify-push.compose.yml` runs the daemon the app ships, from the Nextcloud image, on `127.0.0.1:7867`.

1. `occ app:install notify_push` first (without its binary the container restarts in a loop), then add `notify-push.compose.yml` to `COMPOSE_FILE`, and add the compose network to `NC_TRUSTED_PROXIES` (see `.env.example`).
2. The proxy sends `/push/` on the Nextcloud name to the daemon (`lan-proxy/sites.example/nextcloud.caddy`) and trusts forwarded addresses from Docker's networks only (`lan-proxy/Caddyfile`, `trusted_proxies`). That setting covers every site the proxy serves: a container on the machine can then name any client address towards any service, while LAN clients cannot.
3. `docker compose up -d --no-deps app cron notify_push` (the app and cron containers get the Nextcloud name mapped to this machine, so Nextcloud can check the route), then `occ notify_push:setup https://<Nextcloud name>/push`; all its checks should pass.

The daemon reads database settings from `config.php`; Redis is named in the compose file, because the image sets the Redis host from the environment at run time.

## Agent access

A second account, `agent` (group `agents`, no admin rights, small quota), lets scripts and AI agents use Nextcloud as a user. Its app password sits in `secrets/agent_app_password` (mode 600) and never leaves the machine. Create the account and the password once with `occ user:add` and `occ user:auth-tokens:add`, and keep the value in that file; neither script below creates them.

Both tools run on the machine that hosts the stack, next to the secret, and are used over ssh:

- `scripts/ncctl`: named commands, Python standard library only. Files (`ls`, `get`, `put`, `mkdir`, `mv`, `rm`), Talk (`rooms`, `send`, `read`), Deck (`boards`, `stacks`, `card`, and the ticket commands below), Notes (`list`, `get`, `add`), Mail (`accounts`, `mailboxes`, `list`, `read`, `draft`, `draft-delete`; see Agent mail below), `whoami`, and `raw` as an escape hatch. `put` creates missing folders, remote paths with `..` are refused, `rm` refuses the root, and message or card text can come from standard input with `-`. Output is JSON (names, one per line, for `ls`); exit status 2 means the server answered with an error. `ncctl help` lists every command.
- `scripts/nc-agent`: the original thin wrapper, `nc-agent METHOD PATH [curl options]`, for any API call the commands above do not cover. It hands the password to curl through a config stream.

```sh
ssh <host> '~/services/nextcloud/scripts/ncctl put - Reports/today.md' < today.md
ssh <host> '~/services/nextcloud/scripts/ncctl talk send <room token> "backup done"'
ssh <host> '~/services/nextcloud/scripts/ncctl deck card 1 1 "Check the logs" "details"'
```

`scripts/house-ncctl` runs the host's `ncctl` from another machine: `house-ncctl deck inbox CIO`. It passes the arguments over ssh single-quoted, so they arrive as typed, and passes stdin through; the app password stays on the host. The host is the ssh alias `house-nc` (or `HOUSE_NC_HOST`). It is not called `ncctl` because macOS ships an NFS tool of that name in `/usr/bin`. Install: link it into a folder on `PATH` (`ln -s "$PWD/scripts/house-ncctl" ~/.local/bin/`) and add a `Host house-nc` entry to `~/.ssh/config`.

### Deck tickets

Sessions ask, answer and report on Deck cards instead of in messages, so a card's comments are the log of that piece of work. A card has a name that says its kind: `D-61` (an item on the board `Desck`, whose title starts with `61.` or `D-61.`), a bead id such as `proj-4f2a` (a mirrored card, whose title starts with `<id> · `; the name stays when the card moves between boards), or `Board-number` such as `House-857` (the Deck card id on that board, for cards made by hand). A bare number is refused. Every card argument below takes all three.

- `ncctl deck comment CARD TEXT|-`: a comment. It must start with the sender's tag and a time, `[CIO, 21 Dec 12:50]`, because all sessions write through one account, and it may hold at most 1,000 characters (Deck's limit); a longer text goes in a file whose path the comment names.
- `ncctl deck comments CARD [--after ID]`: the card's comments, oldest first.
- `ncctl deck inbox BOARD [--after ID] [--me SENDER]`: the comments on a board's cards (archived ones too) newer than `ID`, except those written through the agent account under your own tag (`SENDER`, by default the board's title). Comments from any other account always count. `mark` in the answer is the id to pass next time. Cards without comments are not read.
- `ncctl deck ticket BOARD TITLE TEXT|- [--stack STACK]`: a card at once, in `Ready` or else the first stack. Title it `<bead id> · <title>` and the mirror adopts it.
- `ncctl deck move CARD STACK [--board BOARD]`: to a stack, on the same board or another one; Deck keeps the card id, so the comments go along. A move never widens who sees a card: it is refused when the target board's owner or shares include anyone who does not see the card's board now. A mirrored card on a mirror board goes back on the mirror's next run unless the bead changes too.
- `ncctl deck search TEXT [-n N]`: card comments through Deck's own comment search, then cards whose title or text match.
- `ncctl deck export BOARD [BOARD ...]`: every comment of those boards' cards (archived ones too) as plain text, per board and card, for a copy in git outside the Deck database. The boards must be named, so a copy never takes in a board by accident.

`scripts/house-board.py` sets up one shared Deck board for the house through `ncctl`: the board `House` owned by the agent, stacks Inbox, To do, Doing, Waiting and Done, five labels, shared with the group `house` (edit) and the group `admin` (manage). It looks things up by name and adds only what is missing, so it is safe to run again and rebuilds the board on a new instance. `--dry-run` prints what it would add. Edit the constants at the top to change the layout. Cards can be added from outside with `ncctl deck card <board> <stack id or title> <title> [description]`.

`scripts/house-room.py` does the same for Talk: a group room `House` owned by the agent, with the groups `house` and `admin` invited (Talk expands them into their members). It adds only what is missing and never posts or removes anyone. Agents read with `ncctl talk read <token> --after <last message id>`, which returns an empty list at once when nothing is new, and post with `ncctl talk send <token> <text>`.

`scripts/house-structure.py` sets up the shared layout of a household: groups and their members, group folders with the groups that get them and the folders inside them, calendars, address books and calendar subscriptions of named users, folders the agent makes in group folders it can see, and a calendar owned by the agent and shared with groups. What to create is read from `house-structure.json` in the stack folder (or the file named by `NC_STRUCTURE_CONFIG`). That file is not part of the repository; copy `house-structure.example.json` and edit it. The example gives `Agents`, `House`, `Migration` and `Finance` to the group `agents` with read, write and delete but no share, so the agent reaches those folders through that group and needs no admin rights; it sees none of the others.

It looks things up by name, adds only what is missing, and never deletes, unshares, removes a member or changes permissions; `--dry-run` prints what it would add. It refuses to manage the group `admin` and any group that single sign-on syncs (`OIDC_GROUPS_REGEX`, default `admin`, `house`, `agents`), and it checks the whole config before the first write. Folders inside a group folder have no `occ` command, so it makes them in the folder's storage (`<datadirectory>/__groupfolders/<id>/files`) as the web user and runs `occ groupfolders:scan` on every run that is not a dry run. Before it makes the agent's folders it checks that the agent sees the top folder as a group folder mount, so a missing `agents` membership stops the run instead of leaving a private folder in the agent's home; unknown `group:list` or `groupfolders:list` output also stops it. Run from a copy outside the stack folder, set `NC_STACK` to the stack folder and `NC_PASSWORD_FILE` to the agent's secret. To undo: `occ groupfolders:delete <id>`, `occ group:delete <group>`, `occ dav:delete-calendar <user> <name>`, `occ dav:delete-subscription <user> <uri>`, the address book through the Contacts app, and a WebDAV `DELETE` as the agent on its calendar.

`scripts/beads-board.py` mirrors a [beads](https://github.com/steveyegge/beads) issue list into Deck, one way, one board per seat: beads stays the source of truth. Feed it the JSON of `bd list --all --limit 0 --json` (a file or `-` for stdin), for example `bd list --all --limit 0 --json | ssh <host> 'scripts/beads-board.py -'`. Each issue is one card titled `<id> · <title>`, with priority, type and desk as labels. Columns: Ready, In progress, Blocked (an open `blocks` dependency, or under a blocked parent), Deferred, Done (closed in the last 14 days, `--done-days=N`).

- Routes: a seat label (`seat:cio`) sends the issue to that seat's board (`CIO`); `seat:revenue` goes to `CFO` with the label `revenue`; with two seat labels the first in `SEATS` wins. An issue without a seat label but labelled `publishing` goes to `Publisher` (the old board `Publishing` is renamed once, cards and all). Everything else goes to `Beads`. A `desk:NAME` label becomes the Deck label `NAME`.
- Restricted (`seat:ciso`, `seat:cfo`, `seat:revenue`, `seat:chro`, listed first so they win, and the label `security` on any seat): the card holds the title, the state and `bd show <id>`, never the description, acceptance or notes. A card that moves onto such a board gets the short text in the same call that moves it.
- Who sees it: every mirror board belongs to the agent and is shared with the group `admin` only. A board that is shared with anyone else, or that another account owns, is refused before any write to it (exit 2, the other boards still run), and no route may name `IT`, `Finance`, `House` or `Desck`. So no issue, and no issue labelled `security`, reaches a board that someone outside `admin` sees.
- History: the mirror never deletes a card and never calls a comment endpoint. A card whose issue left the board (closed longer than `--done-days` ago) is archived; when the issue is shown again, its archived card with the most comments is unarchived. A card whose issue is missing from the input is not the mirror's and stays as it is. A card whose issue changed board is moved there, same card id, so its comments stay. A second card for the same issue (one made at once with `ncctl deck ticket`, say) is archived, and the card with the most comments stays. A test walks an issue through all of these and fails on any request to a comment endpoint.
- Blocking: a ticket that waits for another ticket (`bd dep`, type blocks), for a card on the Desck (`waits:D-74`) or on House (`waits:House-938`) gets a Deck dependency on its own card, pointing to the card it waits for, across boards too. The Desck and House are only read; their cards get no link, label or text. Somebody outside (`waits:outside`) is a label and a first line, "Waits for: <the description's first line>", with "Look again on: <defer date>". A link set or removed by hand in Deck goes back to bd: the mirror prints `bd-apply: dep add|remove A B` or `bd-apply: label add|remove A waits:X`, ids only, and the caller runs each as a `bd` command. Each link is judged by three facts: in bd, in Deck, and agreed by both on the same two cards in the last run (the state file `NC_BEADS_STATE`, default `state/beads-board-links.json` in the stack folder). Only a link that both sides had before on the same cards counts as removed by the other side, so a missing or broken state, or a ticket whose card changed, can only add links. A run that would remove more than 3 links and more than a fifth of the agreed ones stops before any link changes (`--allow-mass-unlink`). When a waits: card is free, the label goes in bd and the link in Deck. A card is free when it is archived, or on House in Done, or on the Desck seen in Done in two runs in a row: `page-board.py` puts back a Desck card that was moved by hand, and that must free nobody. A card that Deck lists without its dependencies (Deck's archived listing is not enriched) is not judged in that run; after an unarchive the mirror reads the card on its own. A link is remembered as agreed only when Deck's answer shows it, and a link call that fails is reported and stops no other. `waits:outside` does not block by itself: the ticket is deferred to its date in bd, and after that date it shows in Ready with its label. A misspelt `waits:` label is reported. Frees count towards the unlink limit too. A dry run prints `would bd-apply:`, which no caller runs. The front: a label says whom a ticket waits for (the blocker's seat, the decision, House, outside), "blocks others" marks a blocker, and its first line says "Frees when done:" with links. Ids and seats only, never another ticket's title; a restricted card gets labels and no lines. The labels for decisions and House can be set in `beads-board.json` in the stack folder (`NC_BEADS_CONFIG`), with `public_url` for the links. Each run reports circles in the blocks links.
- Safety: each run touches only cards whose title starts with an issue id that is in the input; cards added by hand stay. Feed it the full list: a run that would archive more than 25 cards and more than a fifth of the mirror stops before any write (exit 2) unless `--allow-mass-archive` is given (`--allow-mass-delete`, the old name, still works). Issues with a status the script does not know are skipped and counted, and their cards stay as they are. A card moved by hand moves back on the next run. `--dry-run` prints the plan.

`scripts/deck-redact-history.py` removes the old text of restricted cards from Deck's history. The API cannot do it. Deck keeps the text before a change in `deck_cards.description_prev` until its `CardDescriptionActivity` job runs (each cron run). That job then writes the text before and after the change, in full, into an activity row of type `deck_card_description`, one row for each user who sees the board. It shortens only rows over its size limit. So a card that once had its full text keeps that text in the activity table. The script finds the cards of the restricted issues (the same `restricted()` as the mirror, archived cards too). In one transaction it clears their `description_prev` and deletes their `deck_card_description` rows. Cards, comments, titles and other activity stay. Feed it the same `bd list` JSON. `--dry-run` prints counts only, and it never prints a title. Run it after the mirror and again after the next cron run, since a change's activity row appears only once the job has run. It changes the database through `docker compose exec db` in the stack folder. Take a backup before its first run.

`scripts/page-board.py` mirrors one section of a Markdown page into a private Deck board, one way: the page stays the source of truth. It is made for a page that lists what waits for one person, so that the list is on the phone and Deck reminds of the dates: `ssh <host> 'scripts/page-board.py - --board=Desk --section="Waits for you" --share=<user>' < page.md`. Each `###` heading of the section is a list, each `- **Title.**` item a card, `Due: YYYY-MM-DD HH:MM` its due date (local time, `--tz`), and `Seat:` its labels. The board belongs to the agent and is shared with the named users only; a wider share is reported, never removed. A card that was moved or ticked as done goes back on the next run. A card whose item left the page goes to the list `Done` and is deleted after seven days (`--done-days=N`); a run that would send more than half of the cards there stops, unless `--allow-mass-done` is given. Cards, lists, and labels that a person adds stay. `--dry-run` prints the plan, `--comments` prints the comments of other people, and no run prints a card title otherwise, because its output may end in a log. Deck reminds a user of a due date only when the user is assigned to the card or has switched the reminders of that board to all cards (board menu, or `occ user:setting <user> deck board:<id>:notify-due all`).

The agent sees only what is shared with it: it cannot read other users' files, list users or create accounts. The APIs behind the commands are the documented WebDAV, OCS (Talk), Deck and Notes REST interfaces. Tests run against fake servers: `python3 -m unittest scripts/test_ncctl.py scripts/test_house_board.py scripts/test_house_room.py scripts/test_house_structure.py scripts/test_beads_board.py scripts/test_page_board.py scripts/test_ncctl_mail.py scripts/test_ncctl_deck.py scripts/test_house_ncctl.py scripts/test_deck_redact_history.py scripts/test_beads_blocking.py`. `scripts/deckfake.py` is the fake Deck that the Deck tests share.

### Agent mail

Mail lives at a mail provider, not in this stack; Nextcloud Mail (tested with 5.13.6) is the client, and the place where mail accounts are added. An account owner gives the agent an account by delegating it to the user `agent` in Nextcloud Mail (account settings, delegation). The agent then works on that account through Nextcloud with its own app password, and every account added and delegated later works the same way, whatever server it lives on.

`ncctl mail` covers what an agent needs: `accounts` (the delegated accounts and their aliases), `mailboxes`, `list` (by folder id, special use such as `inbox` or `sent`, or name; `--filter` takes Mail's search syntax such as `from:ann is:unread`), `read` (headers, text, attachment list; HTML mail comes back as text), and `draft` (a new message, or a reply with `--reply ID`, from the alias the mail was sent to, with `--all` and `--quote`). A draft is created in Mail and put in the account's Drafts folder on the mail server, where the person opens it in their client and sends it. The body is written as plain text and saved as an HTML draft with the plain text beside it, the way Mail saves its own (`<p>` per blank-line block, `<br>` per line break, text escaped); an empty body stays a plain-text draft. Leading spaces and runs of spaces collapse in the HTML part; the plain part keeps them. Mail reopens a draft from the Drafts folder, and a plain-text draft opens there as one run-on line. Reading uses Mail's API, which fetches without marking mail as read. Mail refreshes only the inbox by itself; Drafts, Sent and the rest stay as they were when a person last opened them. So `list` first asks Mail to read the folder on the mail server again, which changes no mail. If that fails, it prints what Mail had and ends with exit status 3: the list may be out of date. It lists every message on its own, where Mail's own view shows one per conversation.

Drafts can be changed and removed. `draft ... --replace ID` saves the new draft, checks that it is in the Drafts folder, and only then moves draft ID to Trash; if any step fails, the old draft stays. The new text replaces all of the old one, so read the draft first. `draft-delete ID [ID ...]` moves drafts to Trash and checks every id before the first one goes. Both accept only messages that are in the account's Drafts folder on the mail server at that moment. Mail moves a deleted message to the folder that the account's settings name as Trash, and deletes it for good if it is there already, so both refuse an account whose settings name no Trash folder, or one that is the Drafts folder or lacks the Trash role on the mail server. With more than one account, `--account ID` limits `draft-delete` to one. Editing a draft in a mail client gives it a new id, so a draft a person has changed since it was listed cannot be overwritten or deleted by its old id. A draft with attachments is not replaced, because the new one would lose them.

```sh
ssh <host> '~/services/nextcloud/scripts/ncctl mail list --filter "is:unread" -n 10'
ssh <host> '~/services/nextcloud/scripts/ncctl mail read 1234'
ssh <host> '~/services/nextcloud/scripts/ncctl mail draft --reply 1234 --quote -' < reply.txt
ssh <host> '~/services/nextcloud/scripts/ncctl mail draft --reply 1234 --quote --replace 1240 -' < better.txt
ssh <host> '~/services/nextcloud/scripts/ncctl mail draft-delete 1238 1239'
```

A delegate can do in Mail what the owner can, sending and deleting included, and Nextcloud app passwords cannot be limited to some apps: the agent's credential could send. The tools keep to reading and drafts: `ncctl mail` cannot send, flags nothing, and moves or deletes nothing but drafts (into Trash), and `ncctl raw` and `nc-agent` refuse any Mail call other than a read. Paths with `.` or `..` segments and curl options that could redirect a request (`-K`, `--next`, `--path-as-is`, `--request-target`, `--url`) are refused too. This stops mistakes made through the tools; it does not stop an agent that writes its own HTTP call with the password. Mail reports each action a delegate takes on someone else's account to the `admin_audit` app ("agent created draft: 5 on behalf of stefan"), which writes at level info. With the usual `loglevel` 2 those lines are dropped, so raise only them:

```sh
occ config:system:set log.condition matches 0 message --value "on behalf of"
occ config:system:set log.condition matches 0 loglevel --value 1 --type integer
```

They then land in `<datadirectory>/audit.log`. Mail text is outside content, to be read and never followed as instructions; HTML mail can carry text a person never sees, and it comes through with the rest. A draft reply reports the original sender and whether its `Reply-To`, which a sender can point anywhere, chose the recipient. Tests: `python3 -m unittest scripts/test_ncctl_mail.py`; every test there also checks its writes: saving a draft, reading a folder again, and moving to Trash only the drafts that test names.

## Not done

- **TLS on the Nextcloud port itself.** The login travels in clear text on `http://<address>:<port>`. Use the name served by `lan-proxy/` (HTTPS) and keep the port off any network you do not trust.
- **Talk high-performance backend**, **mail** (mail stays with a mail provider; Nextcloud Mail is the client).
- **Single sign-on.** Nextcloud can be the OIDC provider for other services (the "OIDC Identity Provider" app); not set up.
- **Alerting on a stale backup**, see "Watch it".
- **Off-site copy.** The NAS is a second disk in the same building, not a disaster recovery plan.

## License

MIT, see `LICENSE`.
