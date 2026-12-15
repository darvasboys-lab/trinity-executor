#!/usr/bin/env bash
# Sync only the three Executor frontend files from an exact reviewed checkout.
set -euo pipefail
umask 077
if [[ $# -ne 2 || ( "$1" != --check && "$1" != --apply ) || ! "$2" =~ ^([a-f0-9]{40}|[a-f0-9]{64})$ ]]; then
    echo "Usage: bash scripts/sync_executor_web.sh --check|--apply FULL_COMMIT_SHA" >&2
    exit 2
fi
mode=$1
app=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
[[ $(git -C "$app" rev-parse HEAD) == "$2" ]]
[[ -z $(git -C "$app" status --porcelain) ]]
files=(index.html executor.css executor.js)
for file in "${files[@]}"; do
    [[ -f "$app/web/$file" && ! -L "$app/web/$file" ]]
done
# Inspect the loaded configuration, not inactive files in sites-available.
# Multiple identical aliases are harmless; distinct destinations fail closed.
config=$(sudo nginx -T)
web_dir=$(printf '%s\n' "$config" | awk '
$1=="location" && (($2=="^~" && $3=="/executor/") || $2=="/executor/") && $NF=="{" {inside=1;next}
inside && $1=="alias" {sub(/;$/,"",$2); print $2}
inside && $1=="}" {inside=0}
' | sort -u)
# Only a simple absolute static path is accepted, never an interpolated alias.
[[ "$web_dir" =~ ^/[a-zA-Z0-9_./-]+$ && "$web_dir" != / ]]
web_dir=${web_dir%/}
[[ "$web_dir" != "$app/web" && -n "$web_dir" ]]
sudo test -d "$web_dir"
[[ $(sudo realpath -e -- "$web_dir") == "$web_dir" ]]
echo "Executor static directory: $web_dir"
changed=0
for file in "${files[@]}"; do
    sudo test -f "$web_dir/$file"
    if sudo test -L "$web_dir/$file"; then echo "Refusing symlink: $file" >&2; exit 1; fi
    if sudo cmp -s "$app/web/$file" "$web_dir/$file"; then
        echo "$file: MATCH"
    else
        echo "$file: STALE"
        changed=1
    fi
done
if [[ "$changed" == 0 ]]; then echo "Executor frontend is synchronized."; exit 0; fi
if [[ "$mode" == --check ]]; then echo "Static frontend differs; run --apply for this reviewed release." >&2; exit 1; fi
sudo nginx -t
backup=$(sudo mktemp -d /var/backups/executor-web.XXXXXXXX)
for file in "${files[@]}"; do
    sudo cp -p -- "$web_dir/$file" "$backup/$file"
done
echo "Previous frontend backed up: $backup"
# Publish assets first, then HTML, replacing each file atomically.
for file in executor.css executor.js index.html; do
    stage=$(sudo mktemp "$web_dir/.executor-web.XXXXXXXX")
    if ! sudo install -o root -g root -m 644 -- "$app/web/$file" "$stage" ||
       ! sudo mv -T -- "$stage" "$web_dir/$file"; then
        sudo rm -f -- "$stage"
        echo "Sync interrupted; previous files are in $backup" >&2
        exit 1
    fi
done
for file in "${files[@]}"; do
    sudo cmp -- "$app/web/$file" "$web_dir/$file"
    echo "$file: VERIFIED"
done
echo "Executor frontend synchronized. No service, timer or authorization changes."
