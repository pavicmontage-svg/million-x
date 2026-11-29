#!/usr/bin/env bash
# MILLION-X Bot app - permanent signing key. Run on YOUR computer (Linux/macOS, Docker running).
# The key is created OUTSIDE the repository, in ~/mxbot-signing/. Never commit it.
set -euo pipefail
dir="$HOME/mxbot-signing"; mkdir -p "$dir"; chmod 700 "$dir"
ks="$dir/mxbot-release.jks"
[ -e "$ks" ] && { echo "Kljuc vec postoji: $ks (ne prepisujem ga)."; exit 1; }
pw="$(head -c 24 /dev/urandom | base64 | tr -d '/+=' )"
docker run --rm -v "$dir:/k" -w /k eclipse-temurin:17 keytool -genkeypair -keystore mxbot-release.jks \
  -alias mxbot -keyalg RSA -keysize 4096 -validity 10000 -storepass "$pw" -keypass "$pw" \
  -dname "CN=MILLION-X Bot, O=pavicmontage, C=HR"
b64="$(base64 < "$ks" | tr -d '\n')"
cat > "$dir/GITHUB-SECRETS.txt" <<TXT
Upisi u GitHub -> pavicmontage-svg/million-x -> Settings -> Secrets and variables -> Actions:

MXBOT_KEYSTORE_B64      = $b64
MXBOT_KEYSTORE_PASSWORD = $pw
MXBOT_KEY_ALIAS         = mxbot
MXBOT_KEY_PASSWORD      = $pw

Nakon upisa ovu datoteku obrisi. Kljuc ($ks) i lozinku spremi u password manager.
TXT
printf 'storeFile=%s\nstorePassword=%s\nkeyAlias=mxbot\nkeyPassword=%s\n' "$ks" "$pw" "$pw" > "$dir/keystore.properties"
chmod 600 "$dir"/*
echo "Gotovo. Novi kljuc: $ks"
echo "Vrijednosti za GitHub secrets: $dir/GITHUB-SECRETS.txt"
