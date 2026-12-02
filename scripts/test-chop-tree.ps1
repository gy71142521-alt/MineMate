param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$Player,
    [Nullable[int]]$RootX, [Nullable[int]]$RootY, [Nullable[int]]$RootZ,
    [string]$BlockName,
    [string]$ToolName,
    [ValidateRange(1, 32)][int]$MaxHeight = 32,
    [ValidateRange(0, 30)][int]$MaxClimbs = 30,
    [ValidateRange(0, 64)][int]$MaxClearBlocks = 64,
    [ValidateRange(300, 500)][int]$DelayMs = 300,
    [ValidateRange(1, 600)][int]$TimeoutSeconds = 600,
    [string]$AgentUrl = 'http://127.0.0.1:8000'
)
$ErrorActionPreference = 'Stop'
$skillBase = $AgentUrl.TrimEnd('/') + '/api/agent/skills'
$executionId = $null
$finished = $false
$arguments = @{ max_height = $MaxHeight; max_climbs = $MaxClimbs
    max_clear_blocks = $MaxClearBlocks; place_delay_ms = $DelayMs }
$rootValues = @($RootX, $RootY, $RootZ) | Where-Object { $null -ne $_ }
if ($rootValues.Count -notin @(0, 3)) { throw 'Provide all of RootX, RootY and RootZ, or omit all three.' }
if ($rootValues.Count -eq 3) { $arguments.root_position = @{ x = $RootX; y = $RootY; z = $RootZ } }
if ($BlockName) { $arguments.block_name = $BlockName }
if ($ToolName) { $arguments.tool_name = $ToolName }
$payload = @{ player = $Player; request_id = 'tree-' + [guid]::NewGuid().ToString('N')
    skill = 'chop_tree'; arguments = $arguments; timeout_seconds = $TimeoutSeconds; max_tool_calls = 192 } | ConvertTo-Json -Depth 8
try {
    $submission = Invoke-RestMethod -Method Post -Uri ($skillBase + '/execute') -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 15
    if (-not $submission.success) { throw 'Skill submission failed.' }
    $executionId = $submission.data.execution_id
    Write-Host "[Skill] execution_id=$executionId skill=chop_tree"
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds + 30)
    $lastProgress = ''
    while ([DateTime]::UtcNow -lt $deadline) {
        $response = Invoke-RestMethod -Method Get -Uri ($skillBase + '/executions/' + $executionId + '?player=' + $Player) -TimeoutSec 10
        if (-not $response.success) { throw 'Skill status request failed.' }
        $result = $response.data
        $progress = '[Skill] status={0} stage={1} inventory={2} mined={3} climbs={4} cleared={5} calls={6}' -f $result.status, $result.data.stage, $result.data.current_count, @($result.data.mined).Count, $result.data.climbs, $result.data.cleared_blocks, $result.calls
        if ($progress -ne $lastProgress) { Write-Host $progress; $lastProgress = $progress }
        if ($result.status -notin @('pending', 'running')) { $finished = $true; $result | ConvertTo-Json -Depth 24; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $finished) { throw 'Timed out waiting for Skill status.' }
} finally {
    if ($executionId -and -not $finished) {
        try {
            $cancelBody = @{ username = $Player } | ConvertTo-Json
            Invoke-RestMethod -Method Post -Uri ($skillBase + '/executions/' + $executionId + '/cancel') -ContentType 'application/json' -Body $cancelBody -TimeoutSec 10 | Out-Null
        } catch { Write-Warning 'Cancellation not confirmed; use the in-game stop command.' }
    }
}
