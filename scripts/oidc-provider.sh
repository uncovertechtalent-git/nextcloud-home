#!/bin/sh
# Connect Nextcloud to an OIDC provider through the user_oidc app (written for
# Authentik, see README.md, "Single sign-on"). Safe to run again: it updates
# the provider in place. The client secret is read from a file and reaches occ
# as an environment variable passed by name (docker exec -e NAME), so it never
# appears on a command line.
#
#   OIDC_DISCOVERY_URL=https://idp.example.org/application/o/nextcloud/.well-known/openid-configuration \
#   OIDC_SECRET_FILE=secrets/oidc_client_secret \
#   scripts/oidc-provider.sh
#
# Optional: OIDC_PROVIDER (button name, default Authentik), OIDC_CLIENT_ID
# (default nextcloud), OIDC_GROUPS_REGEX (default ^(admin|house|agents)$).
#
# What the provider must send, in the scope "nextcloud":
#   nextcloud_uid     the Nextcloud user id. With unique uids off and user_oidc's
#                     soft auto provision (on by default), a login with an id
#                     that already exists lands in that account. The provider
#                     must never send the ids of accounts that stay local.
#   nextcloud_groups  Nextcloud group ids. Only groups matching the regex are
#                     added or removed; every other group is left alone. Users in
#                     none of them cannot log in through the provider.
# Local logins stay: the login form is kept for break-glass and app-password users.
set -eu
cd "$(dirname "$0")/.."

: "${OIDC_DISCOVERY_URL:?set OIDC_DISCOVERY_URL}"
: "${OIDC_SECRET_FILE:?set OIDC_SECRET_FILE}"
PROVIDER="${OIDC_PROVIDER:-Authentik}"
CLIENT_ID="${OIDC_CLIENT_ID:-nextcloud}"
GROUPS_REGEX="${OIDC_GROUPS_REGEX:-^(admin|house|agents)\$}"
[ -s "$OIDC_SECRET_FILE" ] || { echo "$OIDC_SECRET_FILE is missing or empty" >&2; exit 66; }

occ() { docker compose exec -T -u www-data app php occ "$@"; }

occ app:install user_oidc >/dev/null 2>&1 || occ app:enable user_oidc >/dev/null
# The provider sits on a private address (the LAN, or this host through
# oidc.compose.yml); Nextcloud's HTTP client refuses those unless allowed. This
# relaxes Nextcloud's guard against requests to internal addresses for every
# feature, not only user_oidc: acceptable for a LAN-only instance whose users
# are trusted.
occ config:system:set allow_local_remote_servers --type=boolean --value=true >/dev/null
OIDC_CLIENT_SECRET="$(cat "$OIDC_SECRET_FILE")"
export OIDC_CLIENT_SECRET
docker compose exec -T -u www-data -e OIDC_CLIENT_SECRET app php occ user_oidc:provider "$PROVIDER" \
  --clientid="$CLIENT_ID" \
  --clientsecret-env=OIDC_CLIENT_SECRET \
  --discoveryuri="$OIDC_DISCOVERY_URL" \
  --scope="openid email profile nextcloud" \
  --unique-uid=0 \
  --mapping-uid=nextcloud_uid \
  --mapping-display-name=name \
  --mapping-email=email \
  --mapping-groups=nextcloud_groups \
  --group-provisioning=1 \
  --group-whitelist-regex="$GROUPS_REGEX" \
  --group-restrict-login-to-whitelist=1 \
  --send-id-token-hint=1 \
  --check-bearer=0 >/dev/null
unset OIDC_CLIENT_SECRET
# Keep the login form next to the provider button.
occ config:app:set user_oidc allow_multiple_user_backends --value=1 >/dev/null
# occ exits 0 on some failures, so check the result instead of the exit code.
occ user_oidc:provider "$PROVIDER" --output=json | python3 -c '
import json, sys
p = json.load(sys.stdin)
s = p["settings"]
print("provider", p["identifier"], "client", p["clientId"], "scope", p["scope"])
print("uid from", s.get("mappingUid"), "unique uid", s.get("uniqueUid"), "groups from", s.get("mappingGroups"),
      "group sync", s.get("groupProvisioning"), "whitelist", s.get("groupWhitelistRegex"), "login only in whitelist", s.get("restrictLoginToGroups"))
' || { echo "provider $PROVIDER was not created" >&2; exit 1; }
