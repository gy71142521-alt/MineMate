param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$Player,
    [string]$Resource = 'raw_iron',
    [ValidateRange(1, 256)][int]$Count = 3,
    [ValidateSet('quantity', 'whole_vein')][string]$Mode = 'quantity',
    [ValidateSet('region', 'adjacent')][string]$Strategy = 'region',
    [string]$BlockName,
    [string]$ToolName,
    [Nullable[int]]$SeedX, [Nullable[int]]$SeedY, [Nullable[int]]$SeedZ,
    [Nullable[int]]$EntryX, [Nullable[int]]$EntryY, [Nullable[int]]$EntryZ,
    [ValidateRange(0, 64)][int]$MaxClearBlocks = 64,
    [ValidateRange(1, 32)][int]$MaxBlocks = 16,
    [ValidateRange(1, 128)][int]$MaxVolume = 64,
    [ValidateRange(1, 8)][int]$BatchSize = 4,
    [ValidateRange(0, 16)][int]$MaxScaffolds = 8,
    [string]$ScaffoldBlock = 'cobblestone',
    [ValidateRange(300, 500)][int]$DelayMs = 300,
    [ValidateRange(1, 600)][int]$TimeoutSeconds = 600,
    [string]$AgentUrl = 'http://127.0.0.1:8000'
)
$ErrorActionPreference = 'Stop'
$skillBase = $AgentUrl.TrimEnd('/') + '/api/agent/skills'
$executionId = $null
$finished = $false
$arguments = @{ resource = $Resource; mode = $Mode; strategy = $Strategy; max_clear_blocks = $MaxClearBlocks
    max_blocks = $MaxBlocks; max_volume = $MaxVolume; batch_size = $BatchSize; max_scaffolds = $MaxScaffolds
    scaffold_block = $ScaffoldBlock; place_delay_ms = $DelayMs }
if ($Mode -eq 'quantity') { $arguments.count = $Count }
elseif ($PSBoundParameters.ContainsKey('Count') -or $Strategy -eq 'adjacent') { throw 'Whole vein mode requires region strategy and no Count.' }
if ($BlockName) { $arguments.block_name = $BlockName }
if ($ToolName) { $arguments.tool_name = $ToolName }
$seedValues = @($SeedX, $SeedY, $SeedZ) | Where-Object { $null -ne $_ }
if ($seedValues.Count -notin @(0, 3)) { throw 'Provide all of SeedX, SeedY and SeedZ, or omit all three.' }
if ($seedValues.Count -eq 3) { $arguments.seed_position = @{ x = $SeedX; y = $SeedY; z = $SeedZ } }
$entryValues = @($EntryX, $EntryY, $EntryZ) | Where-Object { $null -ne $_ }
if ($entryValues.Count -notin @(0, 3)) { throw 'Provide all of EntryX, EntryY and EntryZ, or omit all three.' }
if ($entryValues.Count -eq 3) { $arguments.entry_position = @{ x = $EntryX; y = $EntryY; z = $EntryZ } }
$targetLabel = if ($Mode -eq 'quantity') { "$Count" } else { 'whole_vein' }
$payload = @{ player = $Player; request_id = 'vein-' + [guid]::NewGuid().ToString('N')
    skill = 'mine_vein'; arguments = $arguments; timeout_seconds = $TimeoutSeconds; max_tool_calls = 192 } | ConvertTo-Json -Depth 8
try {
    $submission = Invoke-RestMethod -Method Post -Uri ($skillBase + '/execute') -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 15
    if (-not $submission.success) { throw 'Skill submission failed.' }
    $executionId = $submission.data.execution_id
    Write-Host "[Skill] execution_id=$executionId mode=$Mode strategy=$Strategy"
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds + 30)
    $lastProgress = ''
    while ([DateTime]::UtcNow -lt $deadline) {
        $response = Invoke-RestMethod -Method Get -Uri ($skillBase + '/executions/' + $executionId + '?player=' + $Player) -TimeoutSec 10
        if (-not $response.success) { throw 'Skill status request failed.' }
        $result = $response.data
        $progress = '[Skill] status={0} stage={1} inventory={2}/{3} mined={4} cleared={5} calls={6}' -f $result.status, $result.data.stage, $result.data.current_count, $targetLabel, $result.data.blocks_mined, $result.data.cleared_blocks, $result.calls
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
