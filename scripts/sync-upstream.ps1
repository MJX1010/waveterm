# Copyright 2026, Command Line Inc.
# SPDX-License-Identifier: Apache-2.0

[CmdletBinding()]
param(
    [string]$Repo = "",
    [string]$Upstream = "upstream",
    [string]$Branch = "main",
    [switch]$NoStash,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($Repo)) {
    $Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

function Write-Step {
    param([string]$Message)
    Write-Host "==> $Message"
}

function Invoke-Git {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Args
    )
    $display = "git " + ($Args -join " ")
    if ($DryRun) {
        Write-Host "DRY-RUN $display"
        return
    }
    & git -C $Repo @Args
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed: $display"
    }
}

function Get-GitOutput {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Args
    )
    $output = & git -C $Repo @Args 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw ($output -join "`n")
    }
    return $output
}

if (!(Test-Path -LiteralPath $Repo)) {
    throw "Repo path does not exist: $Repo"
}

$isWorkTree = (Get-GitOutput @("rev-parse", "--is-inside-work-tree") | Select-Object -First 1)
if ($isWorkTree -ne "true") {
    throw "Not a git worktree: $Repo"
}

$currentBranch = (Get-GitOutput @("branch", "--show-current") | Select-Object -First 1)
if ([string]::IsNullOrWhiteSpace($currentBranch)) {
    throw "Detached HEAD is not supported by this sync script"
}

if ($Upstream.StartsWith("-") -or @(Get-GitOutput @("remote")) -cnotcontains $Upstream) {
    throw "Select a configured upstream remote."
}
if ([string]::IsNullOrWhiteSpace($Branch) -or $Branch.StartsWith("-")) {
    throw "Invalid upstream branch."
}
$null = Get-GitOutput @("check-ref-format", "refs/heads/$Branch")
Write-Step "Repo: $Repo"
Write-Step "Current branch: $currentBranch"
Write-Step "Merging $Upstream/$Branch"

function Test-LocalChanges {
    return @(Get-GitOutput @("status", "--porcelain")).Count -gt 0
}

if ($NoStash -and (Test-LocalChanges)) {
    throw "Working tree has local changes. Commit them or rerun without -NoStash."
}

# A failed fetch must never hide local edits. Pin the fetched commit even
# when the remote's fetch refspec does not maintain a tracking branch.
Write-Step "Fetching upstream"
Invoke-Git @("fetch", $Upstream, $Branch)
$target = "$Upstream/$Branch"
if (-not $DryRun) {
    $target = Get-GitOutput @("rev-parse", "--verify", "FETCH_HEAD^{commit}")
}
if ((Get-GitOutput @("branch", "--show-current")) -cne $currentBranch) {
    throw "Current branch changed during fetch. Stopping before merge."
}

$stashId = $null
$marker = "fork-sync-$([guid]::NewGuid().ToString('N'))"
if (Test-LocalChanges) {
    if ($NoStash) { throw "Working tree changed during fetch." }
    Write-Step "Stashing local changes"
    Invoke-Git @("stash", "push", "--include-untracked", "-m", $marker)
    if ($DryRun) {
        $stashId = "<sync-stash>"
    } else {
        $entry = Get-GitOutput @("stash", "list", "-1", "--format=%H %gs")
        if ($entry -notmatch "^([0-9a-f]+) .+ $marker$" -or (Test-LocalChanges)) {
            throw "Cannot verify a clean tree and our stash. Inspect git status and git stash list for $marker."
        }
        $stashId = $Matches[1]
    }
}

try {
    Write-Step "Merging upstream branch"
    Invoke-Git @("merge", "--no-edit", $target)
    if ($stashId) {
        Write-Step "Restoring stashed local changes"
        # Always use our immutable commit ID, never pop another session's stash.
        Invoke-Git @("stash", "apply", "--index", $stashId)
        if ($DryRun -or (Get-GitOutput @("stash", "list", "-1", "--format=%H")) -eq $stashId) {
            Invoke-Git @("stash", "drop", "stash@{0}")
        } else {
            Write-Warning "Stash order changed. Restored edits and kept $marker in the stash list."
        }
    }
} catch {
    if ($stashId) {
        Write-Warning "Inspect git status before continuing. Your pre-sync changes are saved as $marker ($stashId)."
    }
    throw
}

Write-Step "Sync complete"
