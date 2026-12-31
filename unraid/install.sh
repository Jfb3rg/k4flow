#!/bin/bash
# Prepare an Unraid template and local image. Does not start or replace containers.
set -euo pipefail
version=0.24.12
base="https://github.com/Jfb3rg/k4flow/releases/download/v$version"
image="ghcr.io/jfb3rg/k4flow:$version"
templates=/boot/config/plugins/dockerMan/templates-user
data=/mnt/user/appdata/k4flow
target="$templates/my-K4Flow.xml"
[[ $(uname -m) == x86_64 && -d /boot/config/plugins/dockerMan && -d /mnt/user ]] ||
    { echo "Kör i Unraids terminal på x86-64 med array och Docker igång."; exit 1; }
[[ ! -e "$target" && ! -L "$target" ]] || { echo "Mallen finns redan. Ingen ändring gjord."; exit 1; }
docker info >/dev/null
if docker container inspect K4Flow >/dev/null 2>&1; then
    echo "Containern K4Flow finns redan. Installationen avbröts."
    exit 1
fi
if [[ -e "$data" || -L "$data" ]]; then
    [[ -d "$data" && ! -L "$data" && -z "$(ls -A "$data")" ]] ||
        { echo "Appdata finns redan. Ingen befintlig journal ändras."; exit 1; }
fi
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
cd "$temp"
for file in SHA256SUMS my-K4Flow.xml k4flow-amd64.tar.gz; do
    curl -fLsS --retry 3 "$base/$file" -o "$file"
done
sha256sum -c SHA256SUMS
docker load -i k4flow-amd64.tar.gz
docker image inspect "$image" >/dev/null
latest=ghcr.io/jfb3rg/k4flow:latest
if ! docker image inspect "$latest" >/dev/null 2>&1; then
    docker tag "$image" "$latest"
fi
if [[ ! -d "$data" ]]; then
    mkdir -p "$data"
    chown 99:100 "$data"
    chmod 750 "$data"
fi
mkdir -p "$templates"
cp -n my-K4Flow.xml "$target"
echo "Klart. Välj Docker → Add Container → K4Flow, ange lösenord och välj Apply."
