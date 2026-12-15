#!/usr/bin/env bash
# One-shot: copy the document and the secrets from Azure to Google Cloud.
# Needs `az login` and `gcloud auth login`; run it with edits frozen and before the
# first release is deployed to Cloud Run, or the app starts an empty document.
# `az account set` to the OLD subscription first; the script prints which one it reads.
# Safe to re-run: it replaces something that differs only when named with --overwrite.
#
# Values are held in shell variables and piped, so none lands on disk or on a command
# line, and a download that fails part-way uploads nothing.
set -euo pipefail

group=rg-finances-dev
container=state
project=jaywithers-finances-dev
bucket=gs://jaywithers-finances-dev-state/

document=finances.json
secrets=(
  APP-PASSCODE
  BACKUP-AGE-DRILL-KEY
  DIGEST-EMAIL-TO
  R2-ACCESS-KEY-ID
  R2-SECRET-ACCESS-KEY
  RESEND-API-KEY
)

usage() {
  echo "usage: $0 [--overwrite <name>]..." >&2
  echo "names: $document ${secrets[*]}" >&2
  exit 2
}

overwrite=" "
while (($#)); do
  [[ "$1" == --overwrite && $# -ge 2 ]] || usage
  [[ " $document ${secrets[*]} " == *" $2 "* && "$2" != *" "* && -n "$2" ]] || usage
  overwrite+="$2 "
  shift 2
done

die() {
  echo "error: $*" >&2
  exit 1
}

overwriting() {
  [[ "$overwrite" == *" $1 "* ]]
}

# rg-finances-dev also exists in the new subscription, so say which one this reads.
echo "reading from Azure subscription: $(az account show --query name -o tsv)"

# The names carry a random suffix, so they are looked up in the group.
vault="$(az keyvault list --resource-group "$group" --query '[0].name' -o tsv)"
account="$(az storage account list --resource-group "$group" --query '[0].name' -o tsv)"
[[ -n "$vault" && -n "$account" ]] || die "no Key Vault or storage account in $group"

blob() {
  az storage blob "$1" --account-name "$account" --container-name "$container" \
    --name "$2" --auth-mode login "${@:3}"
}

# `printf x` keeps the trailing newlines that $(...) would strip.
copy_blob() {
  local name="$1" data existing copied
  local url="$bucket$name"
  data="$(blob download "$name" --file /dev/stdout --no-progress --max-connections 1 -o none && printf x)"
  # A failed read can't be told from an absent object, so the upload is create-only.
  if existing="$(gcloud storage cat "$url" 2>/dev/null && printf x)"; then
    if [[ "$existing" == "$data" ]]; then
      echo "$name: already copied"
      return
    fi
    overwriting "$name" || die "$url differs from Azure's. If Cloud Run has been used, overwriting it loses everything saved there since. If Azure's is still the one to keep, re-run with --overwrite $name."
    printf %s "${data%x}" | gcloud storage cp - "$url"
  else
    printf %s "${data%x}" | gcloud storage cp - "$url" --if-generation-match=0
  fi
  copied="$(gcloud storage cat "$url" && printf x)"
  [[ "$copied" == "$data" ]] || die "$url does not match Azure's after the copy"
  echo "$name: copied and verified"
}

copy_secret() {
  local name="$1" value existing versions
  value="$(az keyvault secret show --vault-name "$vault" --name "$name" -o json | jq -j .value && printf x)"
  value="${value%x}"
  versions="$(gcloud secrets versions list "$name" --project "$project" --filter=state=ENABLED --limit=1 --format='value(name)')"
  if [[ -n "$versions" ]]; then
    existing="$(gcloud secrets versions access latest --secret "$name" --project "$project" && printf x)"
    if [[ "${existing%x}" == "$value" ]]; then
      echo "$name: already copied"
      return
    fi
    overwriting "$name" || die "$name already has a different value. If Key Vault's is the one to keep, re-run with --overwrite $name."
  fi
  printf %s "$value" | gcloud secrets versions add "$name" --project "$project" --data-file=-
  echo "$name: copied"
}

# The document first: without it there is nothing to move.
[[ "$(blob exists "$document" --query exists -o tsv)" == true ]] || die "no $document in $account/$container"
copy_blob "$document"

held="$(az keyvault secret list --vault-name "$vault" --query '[].name' -o tsv)"
missing=()
for name in "${secrets[@]}"; do
  if grep -qFx "$name" <<<"$held"; then
    copy_secret "$name"
  else
    missing+=("$name")
  fi
done

((${#missing[@]} == 0)) || die "not in $vault, so set these by hand (see \`make secrets\`): ${missing[*]}"
echo "done: now run cd-publish with the release tag, and once the new app is checked, stop the old jobs (README: Moving the data from Azure)"
