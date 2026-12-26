$ErrorActionPreference = 'Stop'
$id = [guid]::NewGuid().ToString()
$viewId = "/subscriptions/$id/providers/Microsoft.CostManagement/views/ms:DailyAnomalyByResourceGroup"
$fixture = @{action=$null; writes=0}
function az {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'consumption') {
        return '[{"name":"openclaw-monthly-budget","notifications":{"a":{"enabled":true,"contactEmails":["on@example.com"]},"b":{"enabled":false,"contactEmails":["off@example.com"]}}}]'
    }
    if ($args -contains 'put') {
        if ($fixture.action -and $args -notcontains 'If-Match=v1') { throw 'Missing version guard.' }
        $fixture.action = $input | ConvertFrom-Json
        $fixture.action | Add-Member name 'openclaw-cost-anomaly'
        $fixture.action | Add-Member eTag 'v1'
        $fixture.writes++
        return
    }
    $url = $args[$args.IndexOf('--url') + 1]
    if ($url -like '*/views/*') { return (@{id=$viewId} | ConvertTo-Json) }
    if ($url -like '*/scheduledActions/*') { return ($fixture.action | ConvertTo-Json -Depth 8) }
    @{value=@($fixture.action | Where-Object { $_ })} | ConvertTo-Json -Depth 8
}

$setRule = Join-Path $PSScriptRoot 'set-cost-anomaly.ps1'
& $setRule -SubscriptionId $id -WhatIf
if ($fixture.writes) { throw 'Preview changed the alert.' }
& $setRule -SubscriptionId $id
& $setRule -SubscriptionId $id
if ($fixture.writes -ne 1 -or ($fixture.action.properties.notification.to -join ',') -ne 'on@example.com') {
    throw 'Repeated deployment changed the alert or included disabled contacts.'
}
$fixture.action.properties.schedule.endDate = [datetime]::UtcNow.AddDays(5)
& $setRule -SubscriptionId $id
if ($fixture.writes -ne 2) { throw 'Expiring alert was not renewed.' }
