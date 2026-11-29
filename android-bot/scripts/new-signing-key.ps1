# MILLION-X Bot app - permanent signing key. Run on YOUR computer (Windows PowerShell, Docker Desktop running):
#   powershell -ExecutionPolicy Bypass -File .\scripts\new-signing-key.ps1
# The key is created OUTSIDE the repository, in %USERPROFILE%\mxbot-signing\. Never commit it.
$ErrorActionPreference = "Stop"
$dir = Join-Path $env:USERPROFILE "mxbot-signing"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$ks = Join-Path $dir "mxbot-release.jks"
if (Test-Path $ks) { Write-Host "Kljuc vec postoji: $ks (ne prepisujem ga)."; exit 1 }
$bytes = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$pw = [Convert]::ToBase64String($bytes).Replace("/", "x").Replace("+", "y").Replace("=", "")
docker run --rm -v "${dir}:/k" -w /k eclipse-temurin:17 keytool -genkeypair -keystore mxbot-release.jks `
  -alias mxbot -keyalg RSA -keysize 4096 -validity 10000 -storepass $pw -keypass $pw `
  -dname "CN=MILLION-X Bot, O=pavicmontage, C=HR"
$b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($ks))
$out = Join-Path $dir "GITHUB-SECRETS.txt"
@"
Upisi u GitHub -> pavicmontage-svg/million-x -> Settings -> Secrets and variables -> Actions:

MXBOT_KEYSTORE_B64      = $b64
MXBOT_KEYSTORE_PASSWORD = $pw
MXBOT_KEY_ALIAS         = mxbot
MXBOT_KEY_PASSWORD      = $pw

Nakon upisa ovu datoteku obrisi. Kljuc ($ks) i lozinku spremi u password manager.
"@ | Set-Content -Encoding UTF8 $out
"storeFile=$($ks.Replace('\','/'))`nstorePassword=$pw`nkeyAlias=mxbot`nkeyPassword=$pw" | Set-Content -Encoding ASCII (Join-Path $dir "keystore.properties")
Write-Host "Gotovo. Novi kljuc: $ks"
Write-Host "Vrijednosti za GitHub secrets: $out"
Write-Host "Za lokalni build kopiraj $dir\keystore.properties u android\keystore.properties."
