param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$Player,
    [Parameter(Mandatory = $true)]
    [ValidateSet('inspect_excavation_region', 'terrain_step', 'excavate_region_batch', 'jump_place')][string]$Tool,
    [int[]]$Position,
    [int[]]$Min,
    [int[]]$Max,
    [string]$BlockName,
    [ValidateSet('east', 'west', 'north', 'south', 'up', 'down')][string]$Direction = 'east',
    [ValidateSet('auto', 'flat', 'ascend', 'descend')][string]$Mode = 'auto',
    [ValidateSet('auto', 'north', 'south', 'west', 'east')][string]$EntrySide = 'auto',
    [Nullable[int]]$TargetY,
    [string]$ScaffoldBlock = 'cobblestone',
    [ValidateRange(300, 500)][int]$DelayMs = 300,
    [ValidateRange(1, 16)][int]$MaxBlocks = 4,
    [ValidateRange(1, 32)][int]$MaxSteps = 16,
    [string]$NodeUrl = 'http://127.0.0.1:3000'
)
$ErrorActionPreference = 'Stop'
function Convert-Point([int[]]$Coordinates) {
    if ($Coordinates.Count -ne 3) { throw 'A position requires exactly three integers: X,Y,Z.' }
    return @{ x = $Coordinates[0]; y = $Coordinates[1]; z = $Coordinates[2] }
}
$toolArguments = @{}
switch ($Tool) {
    'inspect_excavation_region' {
        if (-not $BlockName) { throw 'BlockName is required for region inspection.' }
        $toolArguments = @{ position = (Convert-Point $Position); block_name = $BlockName }
    }
    'jump_place' {
        $toolArguments = @{ block_name = $ScaffoldBlock; place_delay_ms = $DelayMs }
    }
    'terrain_step' {
        $toolArguments = @{ direction = $Direction; mode = $Mode; scaffold_block = $ScaffoldBlock; place_delay_ms = $DelayMs }
        if ($null -ne $TargetY) { $toolArguments.target_y = $TargetY }
    }
    'excavate_region_batch' {
        $toolArguments = @{ bounds = @{ min = (Convert-Point $Min); max = (Convert-Point $Max) }
            max_blocks = $MaxBlocks; max_steps = $MaxSteps; scaffold_block = $ScaffoldBlock; place_delay_ms = $DelayMs; entry_side = $EntrySide }
    }
}
$base = $NodeUrl.TrimEnd('/')
$catalog = Invoke-RestMethod -Method Get -Uri ($base + '/api/tools') -TimeoutSec 10
if (-not $catalog.success) { throw 'Could not read Node tool catalog.' }
if (-not ($catalog.data.tools | Where-Object name -eq $Tool)) { throw 'Tool not registered. Restart Node first.' }
$requestId = 'excavation-' + [guid]::NewGuid().ToString('N')
Write-Host ('[Tool] request_id={0} tool={1}' -f $requestId, $Tool)
$payload = @{ username = $Player; requestId = $requestId; tool = $Tool; arguments = $toolArguments
    instanceId = $catalog.data.instanceId; generation = $catalog.data.generation } | ConvertTo-Json -Depth 10
# Only submit once. Timeout/uncertain must be inspected, never automatically retried.
try {
    $result = Invoke-RestMethod -Method Post -Uri ($base + '/api/tools/execute') -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 35
    $result | ConvertTo-Json -Depth 24
} catch {
    Write-Warning ('Request not confirmed. Inspect the original receipt before retrying: {0}/api/tools/requests/{1}?username={2}&instanceId={3}' -f $base, $requestId, $Player, $catalog.data.instanceId)
    throw
}
