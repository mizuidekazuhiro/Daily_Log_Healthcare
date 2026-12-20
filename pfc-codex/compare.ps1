param(
    [Parameter(Mandatory=$true)][string]$Manifest,
    [Parameter(Mandatory=$true)][string]$Pin,
    [Parameter(Mandatory=$true)][ValidateSet('morning','status','report')][string]$Action
)
$ErrorActionPreference = "Stop"
if ((Get-FileHash -LiteralPath $Manifest).Hash -ne $Pin) {throw 'manifest_changed'}
$c = Get-Content -LiteralPath $Manifest -Raw -Encoding UTF8 | ConvertFrom-Json
$root = Split-Path -Parent $PSScriptRoot
foreach ($f in $c.files.PSObject.Properties) {
    $file = Join-Path $root $f.Name
    if ((Get-FileHash -LiteralPath $file).Hash -ne $f.Value) {throw 'review_changed_files'}
}
if ((Get-FileHash -LiteralPath $c.config).Hash -ne $c.config_pin) {throw 'config_changed'}
if ((Get-FileHash -LiteralPath $c.python).Hash -ne $c.python_pin) {throw 'runtime_changed'}
$env:PYTHONUTF8='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONPATH=$null
$env:PFC_OPENAI_KEY=$null
try {
    if ($Action -ne 'report') {
        $secure=Import-Clixml -LiteralPath $c.key
        if ($secure -isnot [Security.SecureString] -or $secure.Length -lt 16) {throw 'credential_unavailable'}
        $env:PFC_OPENAI_KEY=[Net.NetworkCredential]::new('', $secure).Password
    }
    & $c.python -B -s -E -X utf8 (Join-Path $root 'pfc\continuous.py') $c.config $Action
    if ($LASTEXITCODE) {exit 1}
} finally {
    $env:PFC_OPENAI_KEY=$null
}
