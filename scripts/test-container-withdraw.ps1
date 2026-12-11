param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$Player,
    [Parameter(Mandatory = $true)][string]$Item,
    [ValidateRange(1, 16)][int]$Radius = 16,
    [ValidateRange(1, 16)][int]$MaxContainers = 16,
    [ValidateRange(1, 600)][int]$TimeoutSeconds = 300,
    [string]$AgentUrl = 'http://127.0.0.1:8000'
)
$ErrorActionPreference = 'Stop'; $items = @(); $count = 0
foreach ($part in $Item.Split(';')) {
    $pair = $part.Split('=', 2)
    if ($pair.Count -ne 2 -or [string]::IsNullOrWhiteSpace($pair[0]) -or -not [int]::TryParse($pair[1], [ref]$count) -or $count -lt 1 -or $count -gt 4096) { throw 'Item format must be name=count;... with counts 1-4096.' }
    $items += @{ item_name = $pair[0].Trim(); count = $count }
}
$payload = @{ player=$Player; request_id='withdraw-' + [guid]::NewGuid().ToString('N'); skill='withdraw_items'; arguments=@{ items=$items; search_radius=$Radius; max_containers=$MaxContainers }; timeout_seconds=$TimeoutSeconds; max_tool_calls=192 } | ConvertTo-Json -Depth 8
$base = $AgentUrl.TrimEnd('/') + '/api/agent/skills'; $id=$null; $finished=$false
try {
    $response=Invoke-RestMethod -Method Post -Uri ($base+'/execute') -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 15
    if (-not $response.success) { throw 'Skill submission failed.' }; $id=$response.data.execution_id; Write-Host "[Containers] execution_id=$id skill=withdraw_items"
    $deadline=[DateTime]::UtcNow.AddSeconds($TimeoutSeconds+30); $last=''
    while([DateTime]::UtcNow -lt $deadline) { $response=Invoke-RestMethod -Method Get -Uri ($base+'/executions/'+$id+'?player='+$Player) -TimeoutSec 10; $result=$response.data; $line='[Containers] status={0} stage={1} transfers={2} checked={3} errors={4} calls={5}' -f $result.status,$result.data.stage,@($result.data.transfers).Count,$result.data.containers_checked,@($result.data.errors).Count,$result.calls; if($line -ne $last){Write-Host $line;$last=$line}; if($result.status -notin @('pending','running')){$finished=$true;$result|ConvertTo-Json -Depth 24;break};Start-Sleep -Milliseconds 500 }
    if(-not $finished){throw 'Timed out waiting for Skill.'}
} finally { if($id -and -not $finished){try{$body=@{username=$Player}|ConvertTo-Json;Invoke-RestMethod -Method Post -Uri ($base+'/executions/'+$id+'/cancel') -ContentType 'application/json' -Body $body -TimeoutSec 10|Out-Null}catch{Write-Warning 'Cancellation not confirmed.'}} }
