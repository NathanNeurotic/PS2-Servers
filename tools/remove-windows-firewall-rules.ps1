# Remove PS2 Servers Windows Firewall rules.
#
# Run from an elevated PowerShell prompt:
#   powershell -ExecutionPolicy Bypass -File .\tools\remove-windows-firewall-rules.ps1
#
# This only removes firewall rules whose display names start with "PS2 Servers - ".
# It does not enable, disable, install, or remove Windows SMB1 optional features.
# Uses the HNetCfg.FwPolicy2 COM API and PowerShell 2.0-compatible syntax so it
# works on Windows 7 as well as Windows 8/10/11.

$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal(
    [Security.Principal.WindowsIdentity]::GetCurrent()
)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "This script must be run from an elevated (Administrator) PowerShell prompt."
    exit 1
}

function Get-FwRuleOrNull($fw, $name) {
    try {
        return $fw.Rules.Item($name)
    } catch {
        $ex = $_.Exception
        if ($ex.InnerException) { $ex = $ex.InnerException }
        $notFound = ($ex -is [System.IO.FileNotFoundException]) -or (
            ($ex -is [System.Runtime.InteropServices.COMException]) -and ($ex.ErrorCode -eq -2147024894)
        )
        if ($notFound) { return $null }
        throw
    }
}

$fw = New-Object -ComObject HNetCfg.FwPolicy2
$prefix = "PS2 Servers - *"
$names = @()
foreach ($rule in $fw.Rules) {
    if ($rule.Name -like $prefix) {
        $names += $rule.Name
    }
}

if ($names.Count -eq 0) {
    Write-Host "No PS2 Servers firewall rules found."
    exit 0
}

$unique = @()
foreach ($name in $names) {
    if ($unique -notcontains $name) {
        $unique += $name
    }
}

foreach ($name in $unique) {
    Write-Host ("Removing firewall rule: " + $name)
    for ($i = 0; $i -lt 32; $i++) {
        $probe = Get-FwRuleOrNull $fw $name
        if (-not $probe) { break }
        $fw.Rules.Remove($name)
    }
    if (Get-FwRuleOrNull $fw $name) {
        throw ("Firewall rule could not be removed: " + $name)
    }
}

Write-Host ("Removed PS2 Servers firewall rules: " + $names.Count)
