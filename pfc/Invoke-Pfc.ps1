# Dot-source only from the existing Windows meal wrapper, after the original job.
function Invoke-MealPfc {
    param([string]$State, [string]$Secrets)
    $dir = Assert-PrivateDirectory $State
    $settings = Join-Path $dir 'pfc.json'
    if (-not (Test-Path -LiteralPath $settings)) { return }
    $pfc = Get-Content -LiteralPath $settings -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($pfc.mode -eq 'OFF') { return }
    if ($pfc.mode -notin @('SHADOW','LIVE')) { throw 'mode' }
    $source = Assert-PrivateDirectory $Secrets
    $names = @('PFC_NOTION_TOKEN','PFC_DROPBOX_ID','PFC_DROPBOX_SECRET','PFC_DROPBOX_REFRESH')
    if ($pfc.mode -eq 'LIVE') { $names += 'PFC_SYNC_TOKEN' }
    if ($pfc.mode -eq 'SHADOW') { $names = @('PFC_NOTION_TOKEN','PFC_TEST_DROPBOX_ID','PFC_TEST_DROPBOX_SECRET','PFC_TEST_DROPBOX_REFRESH') }
    if ($pfc.mode -eq 'LIVE' -and $pfc.environment -eq 'production' -and $pfc.PSObject.Properties['live_ai'] -and $pfc.live_ai -eq $true -and $pfc.paid -eq $true -and $pfc.trial -eq $false) {
        if (Test-Path -LiteralPath (Join-Path $source 'PFC_LIVE_OPENAI_KEY.clixml')) { $names += 'PFC_LIVE_OPENAI_KEY' }
    }
    $proc = New-Object Diagnostics.Process
    try {
        $info = $proc.StartInfo
        $info.UseShellExecute = $false
        $info.EnvironmentVariables.Remove("PFC_LIVE_OPENAI_KEY")
        $info.EnvironmentVariables.Remove("PFC_OPENAI_KEY")
        $info.CreateNoWindow = $true
        $info.FileName = [IO.Path]::GetFullPath($pfc.python)
        $info.WorkingDirectory = $PSScriptRoot
        $info.Arguments = '-B -X utf8 job.py run --config "' + $settings + '"'
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        foreach ($name in $names) {
            try {
                $path = Assert-OutsideRepository (Join-Path $source ($name+'.clixml'))
                $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
                foreach ($rule in (Get-Acl -LiteralPath $path -ErrorAction Stop).GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
                    if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin @($sid,'S-1-5-18')) { throw 'acl' }
                }
                $secure = Import-Clixml -LiteralPath $path -ErrorAction Stop
                $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
                try { $info.EnvironmentVariables[$name] = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
                finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr); $secure.Dispose() }
            } catch {
                if ($name -ne 'PFC_LIVE_OPENAI_KEY') { throw }
                $info.EnvironmentVariables.Remove($name)
            }
        }
        $null = $proc.Start()
        $out = $proc.StandardOutput.ReadToEndAsync()
        $err = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(480000)) { $proc.Kill(); throw 'pfc_timeout' }
        if ($proc.ExitCode -ne 0) { throw 'pfc_pending' }
    } finally {
        foreach ($name in $names) { $proc.StartInfo.EnvironmentVariables.Remove($name) }
        $proc.Dispose()
    }
}
