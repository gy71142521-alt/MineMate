param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$Player,
    [ValidateSet('receive', 'inventory', 'container')][string]$Mode = 'receive',
    [string]$Item,
    [int]$SourceX,
    [int]$SourceY,
    [int]$SourceZ,
    [switch]$NewSource,
    [ValidateRange(1, 60)][int]$ReceiveSeconds = 10,
    [ValidateRange(1, 16)][int]$Radius = 16,
    [ValidateRange(1, 16)][int]$MaxContainers = 8,
    [ValidateRange(1, 96)][int]$MaxTransfers = 64,
    [ValidateRange(1, 192)][int]$MaxToolCalls = 192,
    [ValidateRange(1, 600)][int]$TimeoutSeconds = 300,
    [string]$AgentUrl = 'http://127.0.0.1:8000'
)
$ErrorActionPreference = 'Stop'
$items = @()
if ($Item) {
    foreach ($part in $Item.Split(';')) {
        $pair = $part.Split('=', 2)
        $count = 0
        if ($pair.Count -ne 2 -or [string]::IsNullOrWhiteSpace($pair[0]) -or
            -not [int]::TryParse($pair[1], [ref]$count) -or $count -lt 1 -or $count -gt 4096) {
            throw 'Item must be name=count;... with counts 1-4096.'
        }
        $items += @{ item_name = $pair[0].Trim(); count = $count }
    }
}
if ($items.Count -gt 8) { throw 'At most 8 item names per task.' }
if ($Mode -eq 'inventory' -and $items.Count -eq 0) { throw 'Inventory mode requires -Item.' }
$coordinates = @('SourceX', 'SourceY', 'SourceZ' | Where-Object { $PSBoundParameters.ContainsKey($_) })
if (($Mode -eq 'container' -and (($NewSource -and $coordinates.Count -ne 0) -or
        (-not $NewSource -and $coordinates.Count -ne 3))) -or
    ($Mode -ne 'container' -and ($coordinates.Count -ne 0 -or $NewSource))) {
    throw 'Container mode requires either -NewSource or all three -SourceX/-SourceY/-SourceZ coordinates. Other modes allow neither.'
}
$arguments = @{ mode = $Mode; items = $items; receive_seconds = $ReceiveSeconds;
    search_radius = $Radius; max_containers = $MaxContainers; max_transfers = $MaxTransfers }
if ($NewSource) { $arguments.source_selection = 'new' }
elseif ($Mode -eq 'container') { $arguments.source_position = @{ x = $SourceX; y = $SourceY; z = $SourceZ } }
$payload = @{ player = $Player; request_id = 'deposit-' + [guid]::NewGuid().ToString('N');
    skill = 'deposit_items'; arguments = $arguments; timeout_seconds = $TimeoutSeconds;
    max_tool_calls = $MaxToolCalls } | ConvertTo-Json -Depth 8
$base = $AgentUrl.TrimEnd('/') + '/api/agent/skills'
$id = $null
$finished = $false
try {
    $response = Invoke-RestMethod -Method Post -Uri ($base + '/execute') -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 15
    if (-not $response.success) { throw 'Skill submission failed.' }
    $id = $response.data.execution_id
    Write-Host "[Containers] execution_id=$id skill=deposit_items mode=$Mode"
    if ($Mode -eq 'receive') { Write-Host '[Containers] Wait for the in-game receipt announcement, then throw items at the Bot feet.' }
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds + 30)
    $last = ''
    while ([DateTime]::UtcNow -lt $deadline) {
        $response = Invoke-RestMethod -Method Get -Uri ($base + '/executions/' + $id + '?player=' + $Player) -TimeoutSec 10
        if (-not $response.success) { throw 'Cannot query Skill execution.' }
        $result = $response.data
        $line = '[Containers] status={0} stage={1} transfers={2} calls={3}' -f $result.status, $result.data.stage, $result.data.transfer_count, $result.calls
        if ($line -ne $last) { Write-Host $line; $last = $line }
        if ($result.status -notin @('pending', 'running')) {
            $finished = $true
            $result | ConvertTo-Json -Depth 24
            break
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $finished) { throw 'Timed out waiting for Skill.' }
} finally {
    if ($id -and -not $finished) {
        try {
            $body = @{ username = $Player } | ConvertTo-Json
            Invoke-RestMethod -Method Post -Uri ($base + '/executions/' + $id + '/cancel') -ContentType 'application/json' -Body $body -TimeoutSec 10 | Out-Null
        } catch { Write-Warning 'Cancellation not confirmed.' }
    }
}
