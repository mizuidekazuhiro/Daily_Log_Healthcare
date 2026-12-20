# Refresh a local comparison manifest only after reviewing the diff and tests.
param([Parameter(Mandatory=$true)][string]$Manifest)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$c = Get-Content -LiteralPath $Manifest -Raw -Encoding UTF8 | ConvertFrom-Json
if ((Get-FileHash -LiteralPath $c.config).Hash -ne $c.config_pin -or
    (Get-FileHash -LiteralPath $c.python).Hash -ne $c.python_pin) {throw 'review_configuration'}
$files = [ordered]@{}
foreach ($file in (Get-ChildItem -LiteralPath (Join-Path $root 'pfc') -File -Filter '*.py' | Where-Object {$_.Name -notlike 'test_*'} | Sort-Object Name)) {
    $files["pfc/$($file.Name)"] = (Get-FileHash -LiteralPath $file.FullName).Hash
}
foreach ($file in @('pfc-codex/parallel.js','pfc-codex/compare.ps1')) {
    $files[$file]=(Get-FileHash -LiteralPath (Join-Path $root $file)).Hash
}
$c.files = $files
$temp = $Manifest+'.new'
if (Test-Path -LiteralPath $temp) {throw 'check_previous_update'}
[IO.File]::WriteAllText($temp,($c | ConvertTo-Json -Depth 6),[Text.UTF8Encoding]::new($false))
[IO.File]::Replace($temp,$Manifest,$Manifest+'.previous')
(Get-FileHash -LiteralPath $Manifest).Hash
