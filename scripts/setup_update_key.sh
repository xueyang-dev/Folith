#!/usr/bin/env bash
# One-time setup of the in-app update signing key. Run by the maintainer only.
#
#   bash scripts/setup_update_key.sh [backup-file]
#
# 1. creates the private key in the backup file (outside the repository, 0600);
# 2. stores it as a secret of the GitHub "release" environment, which only v*
#    tags may use;
# 3. writes the public key into folith/resources/ (safe to commit).
#
# The private key is never printed. Existing keys are never replaced: installed
# copies trust the first one forever.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="xueyang-dev/Folith"
KEY="${1:-$HOME/Folith-release-key/folith-update-key.pem}"
PUBLIC="$ROOT/folith/resources/update-public-key.txt"
MAIN="$(cd "$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)/.." && pwd)"

PYTHON="${FOLITH_BUILD_PYTHON:-}"
for candidate in "$ROOT/venv/bin/python3" "$MAIN/venv/bin/python3"; do
  [[ -z "$PYTHON" && -x "$candidate" ]] && PYTHON="$candidate"
done
PYTHON="${PYTHON:-python3}"

[[ ! -e "$PUBLIC" ]] || { echo "A public key is already set up: $PUBLIC" >&2; exit 1; }
[[ ! -e "$KEY" ]] || { echo "A private key already exists: $KEY" >&2; exit 1; }
case "$KEY" in "$ROOT"/*|"$MAIN"/*) echo "Keep the private key outside the repository" >&2; exit 1 ;; esac
gh auth status >/dev/null 2>&1 || { echo "Sign in first: gh auth login" >&2; exit 1; }
if gh secret list -R "$REPO" --env release 2>/dev/null | grep -q '^FOLITH_UPDATE_PRIVATE_KEY'; then
  echo "GitHub already holds a release key" >&2; exit 1
fi

echo "1/3 GitHub: release environment for v* tags"
gh api -X PUT "repos/$REPO/environments/release" --input - >/dev/null <<'JSON'
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
policies="repos/$REPO/environments/release/deployment-branch-policies"
if ! gh api "$policies" --jq '.branch_policies[] | .type + ":" + .name' | grep -qx 'tag:v\*'; then
  gh api -X POST "$policies" -f name='v*' -f type=tag >/dev/null
fi

echo "2/3 Create the key and store it as a GitHub secret"
mkdir -p "$(dirname "$KEY")"
chmod 700 "$(dirname "$KEY")"
public="$("$PYTHON" "$ROOT/scripts/create_update_manifest.py" --generate-key "$KEY")"
if ! gh secret set FOLITH_UPDATE_PRIVATE_KEY -R "$REPO" --env release < "$KEY"; then
  rm -f "$KEY"  # created a moment ago and trusted by nobody yet
  echo "GitHub did not accept the secret; nothing was set up. Run this again." >&2
  exit 1
fi

echo "3/3 Write the public key"
printf '%s\n' "$public" > "$PUBLIC"

echo
echo "Done. Public key: $public"
echo "Back up this file somewhere safe (password manager or an offline drive):"
echo "  $KEY"
echo "Without it, installed copies can never receive another in-app update."
