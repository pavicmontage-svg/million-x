# MILLION-X - demo integration test (Windows PowerShell). Usage: .\scripts\run-integration.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Write-Host "Docker Desktop nije instaliran (vidi docs/UPUTE_DOCKER.md)."; exit 1 }
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Napravio sam .env - upiši demo API ključ pa pokreni ponovno."; exit 1 }
if (-not (Select-String -Path .env -Pattern '^BINANCE_DEMO_API_KEY=.+' -Quiet)) { Write-Host "U .env nedostaje BINANCE_DEMO_API_KEY."; exit 1 }

New-Item -ItemType Directory -Force -Path data | Out-Null
docker compose build

Write-Host "`n=== 1/2: provjere samo za citanje (bez naloga) ==="
docker compose run --rm mxbot integration-test

$ans = Read-Host "`nPokrenuti i test NALOGA na DEMO racunu (mala BTCUSDT pozicija + stopovi, sve se zatvara)? [d/N]"
if ($ans -eq "d" -or $ans -eq "D") {
  Write-Host "=== 2/2: test naloga ==="
  docker compose run --rm mxbot integration-test --orders --spot-orders --transfer --yes
}
Write-Host "`nIzvjestaji su u mapi data\reports\ (datoteke integration-*.md i .json)."
