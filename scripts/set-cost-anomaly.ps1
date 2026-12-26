#Requires -Version 7.0
[CmdletBinding(SupportsShouldProcess)]
param([Parameter(Mandatory)][guid]$SubscriptionId)

$ErrorActionPreference = 'Stop'
$scope = "/subscriptions/$SubscriptionId"
$api = '2025-03-01'
$name = 'openclaw-cost-anomaly'
$view = "$scope/providers/Microsoft.CostManagement/views/ms:DailyAnomalyByResourceGroup"
$actions = "$scope/providers/Microsoft.CostManagement/scheduledActions"

function Read-Resource([string]$Path) {
    $json = az rest --subscription $SubscriptionId --method get --url "https://management.azure.com${Path}?api-version=$api" --only-show-errors -o json 2>$null
    if ($LASTEXITCODE -ne 0 -or !$json) { throw 'Could not read the Cost Management resource.' }
    return (($json -join "`n") | ConvertFrom-Json -Depth 50)
}

if ((Read-Resource $view).id -ne $view) {
    throw 'The subscription anomaly view is unavailable.'
}
$budgets = az consumption budget list --subscription $SubscriptionId --only-show-errors -o json 2>$null
if ($LASTEXITCODE -ne 0) { throw 'Could not read the subscription budget.' }
$budget = ($budgets | ConvertFrom-Json) | Where-Object name -eq 'openclaw-monthly-budget'
$contacts = @($budget.notifications.PSObject.Properties.Value | Where-Object enabled |
    ForEach-Object { $_.contactEmails } | Where-Object { $_ } | Sort-Object -Unique)
if (!$contacts.Count) { throw 'No enabled budget email contacts. No alert was written.' }

$list = Read-Resource $actions
if ($list.nextLink) { throw 'Incomplete alert inventory. Check existing actions before proceeding.' }
$existing = $list.value | Where-Object name -eq $name
if ($list.value | Where-Object { $_.name -ne $name -and $_.kind -eq 'InsightAlert' -and $_.properties.viewId -eq $view }) {
    throw 'A different anomaly rule already covers this view.'
}
if ($existing -and ($existing.kind -ne 'InsightAlert' -or $existing.properties.viewId -ne $view -or !$existing.eTag)) {
    throw 'Existing action does not match the expected versioned anomaly alert.'
}
$start = [DateTime]::UtcNow
$body = @{
    kind = 'InsightAlert'
    properties = @{
        displayName = 'OpenClaw subscription cost anomaly'
        viewId = $view
        status = 'Enabled'
        schedule = @{frequency='Daily';startDate=$start.ToString('o');endDate=$start.AddDays(364).ToString('o')}
        notification = @{subject='Unexpected Azure subscription cost change';to=$contacts}
    }
}
function Test-Rule($Rule) {
    return $Rule.kind -eq 'InsightAlert' -and $Rule.properties.status -eq 'Enabled' -and
        $Rule.properties.viewId -eq $view -and $Rule.properties.schedule.frequency -eq 'Daily' -and
        ([datetime]$Rule.properties.schedule.startDate).ToUniversalTime() -le [datetime]::UtcNow -and
        ([datetime]$Rule.properties.schedule.endDate).ToUniversalTime() -gt $start.AddDays(30) -and
        $Rule.properties.notification.to -and !(Compare-Object $contacts @($Rule.properties.notification.to))
}
if (Test-Rule $existing) { Write-Output 'Cost anomaly notification is current.'; return }
if (!$PSCmdlet.ShouldProcess($name, 'Use the existing budget contacts for subscription cost anomalies')) { return }
$headers = @('Content-Type=application/json')
if ($existing) { $headers += "If-Match=$($existing.eTag)" }
$body | ConvertTo-Json -Depth 6 -Compress | az rest --subscription $SubscriptionId --method put `
    --url "https://management.azure.com$actions/${name}?api-version=$api" --headers @headers `
    --body '@-' --only-show-errors -o none 2>$null
if ($LASTEXITCODE -ne 0) { throw 'Cost anomaly rule write failed. Check subscription support and scheduledActions/write.' }
$rule = Read-Resource "$actions/$name"
if (!(Test-Rule $rule)) { throw 'Cost anomaly rule readback did not match the requested schedule and contacts.' }
Write-Output "Verified cost anomaly notification for $($contacts.Count) budget contact(s)."
