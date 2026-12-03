param(
    [string] $Sdk = $env:ANDROID_HOME,
    [string] $Java = $env:JAVA_HOME,
    [string] $BuildTools
)

$ErrorActionPreference = 'Stop'
if (!$Sdk -or !$Java) { throw 'Configura ANDROID_HOME (SDK Android) e JAVA_HOME (JDK 17).' }
if (!$BuildTools) { $BuildTools = Join-Path $Sdk 'build-tools/35.0.1' }
$androidJar = Join-Path $Sdk 'platforms/android-35/android.jar'
$uscita = New-Item -ItemType Directory -Force (Join-Path $PSScriptRoot '../../build/android')
$chiave = Join-Path $uscita 'catalogatore.jks'
$apk = Join-Path $uscita 'Catalogatore-Fotocamera.apk'
$env:JAVA_HOME = $Java

function Esegui($programma, [string[]] $argomenti) {
    & $programma @argomenti
    if ($LASTEXITCODE -ne 0) { throw "Errore durante $programma ($LASTEXITCODE)." }
}

if (!(Test-Path -LiteralPath $chiave)) {
    Esegui (Join-Path $Java 'bin/keytool.exe') @(
        '-genkeypair', '-keystore', $chiave, '-alias', 'catalogatore', '-keyalg', 'RSA', '-keysize', '2048',
        '-storepass', 'android', '-keypass', 'android', '-dname', 'CN=Catalogatore locale', '-validity', '10000')
}

$classi = New-Item -ItemType Directory -Force (Join-Path $uscita 'classi')
Esegui (Join-Path $Java 'bin/javac.exe') @(
    '--release', '8', '-encoding', 'UTF-8', '-classpath', $androidJar, '-d', $classi.FullName,
    (Join-Path $PSScriptRoot 'Scatto.java'))
Esegui (Join-Path $Java 'bin/jar.exe') @('cf', (Join-Path $uscita 'classi.jar'), '-C', $classi.FullName, '.')
Esegui (Join-Path $BuildTools 'd8.bat') @(
    '--lib', $androidJar, '--min-api', '23', '--output', $uscita.FullName, (Join-Path $uscita 'classi.jar'))
$nonFirmato = Join-Path $uscita 'non-firmato.apk'
Esegui (Join-Path $BuildTools 'aapt2.exe') @(
    'link', '-I', $androidJar, '--manifest', (Join-Path $PSScriptRoot 'AndroidManifest.xml'), '-o', $nonFirmato)
Esegui (Join-Path $Java 'bin/jar.exe') @('uf', $nonFirmato, '-C', $uscita.FullName, 'classes.dex')
$allineato = Join-Path $uscita 'allineato.apk'
Esegui (Join-Path $BuildTools 'zipalign.exe') @('-f', '4', $nonFirmato, $allineato)
Esegui (Join-Path $BuildTools 'apksigner.bat') @(
    'sign', '--ks', $chiave, '--ks-pass', 'pass:android', '--out', $apk, $allineato)
Esegui (Join-Path $BuildTools 'apksigner.bat') @('verify', $apk)
Write-Output $apk
