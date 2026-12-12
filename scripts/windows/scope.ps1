# Denial-only access check. Never returns account names, paths, process data or secrets.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$DataPath,
    [int]$SubjectId = 0,
    [switch]$Live
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$caller = $identity.User
if ($null -eq $caller -or $identity.IsSystem -or $identity.IsAnonymous) {
    throw 'A named Windows user is required.'
}
if ($Live -or $SubjectId -ne 0) {
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
    if ($session -le 0 -or $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Elevated and service sessions are not permitted.'
    }
}
if ($DataPath -notmatch '^[A-Za-z]:[\\/]' -or $DataPath.Substring(2).Contains(':')) {
    throw 'An absolute local data path is required.'
}
$path = [IO.Path]::GetFullPath($DataPath)
$profile = [Environment]::GetFolderPath([Environment+SpecialFolder]::UserProfile)
if (-not $profile) { throw 'Current profile unavailable.' }
$profiles = [IO.Directory]::GetParent($profile).FullName.TrimEnd('\') + '\'
if ($path.StartsWith($profiles, [StringComparison]::OrdinalIgnoreCase) -and
    -not $path.StartsWith($profile.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'A different Windows profile is outside the permitted scope.'
}
$drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($path))
if ($drive.DriveType -notin @('Fixed', 'Removable')) { throw 'Non-local storage denied.' }
$cursor = [IO.Path]::GetPathRoot($path)
foreach ($part in $path.Substring($cursor.Length).Split('\')) {
    if (-not $part) { continue }
    $cursor = [IO.Path]::Combine($cursor, $part)
    if (([IO.File]::GetAttributes($cursor) -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'Reparse points are not permitted.'
    }
}
$owner = (Get-Acl -LiteralPath $path).GetOwner([Security.Principal.SecurityIdentifier])
if (-not $caller.Equals($owner)) { throw 'Data owner does not match current Windows user.' }
if ($PSBoundParameters.ContainsKey('SubjectId')) {
    if ($SubjectId -lt 1) { throw 'Invalid process identity.' }
    $subject = @(Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $SubjectId")
    if ($subject.Count -ne 1 -or $subject[0].SessionId -ne $session) {
        throw 'Process session could not be verified.'
    }
    $result = Invoke-CimMethod -InputObject $subject[0] -MethodName GetOwnerSid
    if ($result.ReturnValue -ne 0 -or -not $result.Sid -or $result.Sid -ne $caller.Value) {
        throw 'Process owner could not be verified.'
    }
}
