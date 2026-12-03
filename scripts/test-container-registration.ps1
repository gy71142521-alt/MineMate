param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$Player,
    [ValidateSet('scan', 'list', 'assign')][string]$Action = 'scan',
    [ValidateRange(1, 16)][int]$Radius = 16,
    [ValidateRange(1, 16)][int]$MaxContainers = 8,
    [Nullable[int]]$X, [Nullable[int]]$Y, [Nullable[int]]$Z,
    [ValidateSet('minerals', 'equipment', 'tools', 'brewing', 'enchanting', 'food', 'biomass', 'misc', 'blocks', 'auto')][string]$Category,
    [ValidateRange(1, 600)][int]$TimeoutSeconds = 300,
    [string]$AgentUrl = 'http://127.0.0.1:8000'
)
$ErrorActionPreference = 'Stop'
$skillBase = $AgentUrl.TrimEnd('/') + '/api/agent/skills'
$arguments = @{ action = $Action; search_radius = $Radius; max_containers = $MaxContainers }
$coords = @($X, $Y, $Z) | Where-Object { $null -ne $_ }
if ($coords.Count -notin @(0, 3)) { throw 'Provide X, Y and Z together.' }
if ($coords.Count -eq 3) { $arguments.position = @{ x = $X; y = $Y; z = $Z } }
if ($Action -eq 'assign' -and ($coords.Count -ne 3 -or -not $Category)) { throw 'assign requires X/Y/Z and Category.' }
if ($Category) { $arguments.category = $Category }
if ($Action -ne 'assign' -and $Category) { throw 'Category is only valid with assign.' }
if ($Action -eq 'list' -and $coords.Count -gt 0) { throw 'list does not take a position.' }
$payload = @{ player = $Player; request_id = 'containers-' + [guid]::NewGuid().ToString('N')
    skill = 'register_containers'; arguments = $arguments; timeout_seconds = $TimeoutSeconds; max_tool_calls = 192 } | ConvertTo-Json -Depth 8
$executionId = $null
$finished = $false
try {
    $response = Invoke-RestMethod -Method Post -Uri ($skillBase + '/execute') -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 15
    $executionId = $response.data.execution_id
    if (-not $response.success -or -not $executionId) { throw 'Skill submission failed.' }
    Write-Host "[Containers] execution_id=$executionId action=$Action"
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds + 30)
    $lastProgress = ''
    while ([DateTime]::UtcNow -lt $deadline) {
        $response = Invoke-RestMethod -Method Get -Uri ($skillBase + '/executions/' + $executionId + '?player=' + $Player) -TimeoutSec 10
        if (-not $response.success) { throw 'Skill status request failed.' }
        $result = $response.data
        $progress = '[Containers] status={0} stage={1} observed={2} errors={3} calls={4}' -f $result.status, $result.data.stage, @($result.data.observed).Count, @($result.data.errors).Count, $result.calls
        if ($progress -ne $lastProgress) { Write-Host $progress; $lastProgress = $progress }
        if ($result.status -notin @('pending', 'running')) { $finished = $true; $result | ConvertTo-Json -Depth 24; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $finished) { throw 'Timed out waiting for Skill.' }
} finally {
    if ($executionId -and -not $finished) {
        try {
            $body = @{ username = $Player } | ConvertTo-Json
            Invoke-RestMethod -Method Post -Uri ($skillBase + '/executions/' + $executionId + '/cancel') -ContentType 'application/json' -Body $body -TimeoutSec 10 | Out-Null
        } catch { Write-Warning 'Cancellation not confirmed; use in-game stop.' }
    }
}
