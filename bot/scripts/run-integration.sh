#!/usr/bin/env bash
# MILLION-X - demo integration test (Linux / macOS). Usage: ./scripts/run-integration.sh
set -euo pipefail
cd "$(dirname "$0")/.."

command -v docker >/dev/null || { echo "Docker nije instaliran (vidi docs/UPUTE_DOCKER.md)."; exit 1; }
[ -f .env ] || { cp .env.example .env; echo "Napravio sam .env - upiši demo API ključ pa pokreni ponovno."; exit 1; }
grep -q '^BINANCE_DEMO_API_KEY=.\+' .env || { echo "U .env nedostaje BINANCE_DEMO_API_KEY."; exit 1; }

export MXBOT_UID="$(id -u)" MXBOT_GID="$(id -g)"
mkdir -p data
docker compose build

echo; echo "=== 1/2: provjere samo za čitanje (bez naloga) ==="
docker compose run --rm mxbot integration-test || true

echo
read -r -p "Pokrenuti i test NALOGA na DEMO računu (mala BTCUSDT pozicija + stopovi, sve se zatvara)? [d/N] " ans
if [[ "${ans,,}" == "d" ]]; then
  echo "=== 2/2: test naloga ==="
  docker compose run --rm mxbot integration-test --orders --spot-orders --transfer --yes || true
fi
echo; echo "Izvještaji su u mapi data/reports/ (datoteke integration-*.md i .json)."
