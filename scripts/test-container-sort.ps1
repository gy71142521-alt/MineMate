param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$Player,
    [Parameter(Mandatory = $true)][int]$X,
    [Parameter(Mandatory = $true)][int]$Y,
    [Parameter(Mandatory = $true)][int]$Z,
    [ValidateRange(1, 1024)][int]$MaxClicks = 512,
    [string]$ExpectedContainerId,
    [string]$NodeUrl = 'http://127.0.0.1:3000'
)
$ErrorActionPreference = 'Stop'
$base = $NodeUrl.TrimEnd('/')
$catalog = Invoke-RestMethod -Method Get -Uri ($base + '/api/tools') -TimeoutSec 10
if (-not $catalog.success -or -not ($catalog.data.tools | Where-Object name -eq 'sort_container')) {
    throw 'sort_container is not registered. Restart Node first.'
}
$arguments = @{ position = @{ x = $X; y = $Y; z = $Z }; max_clicks = $MaxClicks }
if ($ExpectedContainerId) { $arguments.expected_container_id = $ExpectedContainerId }
$requestId = 'sort-' + [guid]::NewGuid().ToString('N')
Write-Host ('[Sort] request_id={0} target={1},{2},{3}' -f $requestId, $X, $Y, $Z)
$payload = @{ username = $Player; tool = 'sort_container'; arguments = $arguments; requestId = $requestId;
    instanceId = $catalog.data.instanceId; generation = $catalog.data.generation } | ConvertTo-Json -Depth 8
# Submit once only. An interrupted/uncertain write must never be blindly retried.
try {
    $result = Invoke-RestMethod -Method Post -Uri ($base + '/api/tools/execute') -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 30
    $result | ConvertTo-Json -Depth 24
} catch {
    Write-Warning ('Request not confirmed. Inspect receipt: {0}/api/tools/requests/{1}?username={2}&instanceId={3}' -f $base, $requestId, $Player, $catalog.data.instanceId)
    throw
}
