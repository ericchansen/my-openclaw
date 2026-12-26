targetScope = 'resourceGroup'

param location string
param vmName string = 'openclaw-vm'
param diagnosticsContactEmails array = []
param escalationContactEmails array = []

var logAnalyticsName = 'log-openclaw-${uniqueString(resourceGroup().id)}'
var dataCollectionRuleName = 'dcr-openclaw-${uniqueString(resourceGroup().id)}'
var diagnosticsActionGroupName = 'ag-openclaw-diagnostics'
var escalationActionGroupName = 'ag-openclaw-escalation'

resource vm 'Microsoft.Compute/virtualMachines@2024-07-01' existing = {
  name: vmName
}

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: logAnalyticsName
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
  }
}

resource dataCollectionRule 'Microsoft.Insights/dataCollectionRules@2023-03-11' = {
  name: dataCollectionRuleName
  location: location
  properties: {
    dataSources: {
      performanceCounters: [
        {
          name: 'openclaw-linux-cpu'
          streams: [
            'Microsoft-Perf'
          ]
          samplingFrequencyInSeconds: 300
          counterSpecifiers: [
            'Processor(*)\\% Processor Time'
            'Processor(*)\\% IO Wait Time'
          ]
        }
      ]
      syslog: [
        {
          name: 'openclaw-runtime-health'
          facilityNames: [
            'local6'
          ]
          logLevels: [
            'Notice'
            'Warning'
            'Error'
            'Critical'
            'Alert'
            'Emergency'
          ]
          streams: [
            'Microsoft-Syslog'
          ]
        }
      ]
    }
    destinations: {
      logAnalytics: [
        {
          name: 'openclaw-log-analytics'
          workspaceResourceId: logAnalytics.id
        }
      ]
    }
    dataFlows: [
      {
        streams: [
          'Microsoft-Syslog'
          'Microsoft-Perf'
        ]
        destinations: [
          'openclaw-log-analytics'
        ]
      }
    ]
  }
}

resource monitorAgent 'Microsoft.Compute/virtualMachines/extensions@2024-07-01' = {
  parent: vm
  name: 'AzureMonitorLinuxAgent'
  location: location
  properties: {
    publisher: 'Microsoft.Azure.Monitor'
    type: 'AzureMonitorLinuxAgent'
    typeHandlerVersion: '1.0'
    autoUpgradeMinorVersion: true
    enableAutomaticUpgrade: true
  }
}

resource dataCollectionAssociation 'Microsoft.Insights/dataCollectionRuleAssociations@2023-03-11' = {
  scope: vm
  name: 'openclaw-runtime-health'
  properties: {
    dataCollectionRuleId: dataCollectionRule.id
    description: 'Collect local6 health and five-minute Linux CPU and I/O wait counters. OpenTelemetry files stay local.'
  }
  dependsOn: [
    monitorAgent
  ]
}

resource diagnosticsActionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = if (!empty(diagnosticsContactEmails)) {
  name: diagnosticsActionGroupName
  location: 'global'
  properties: {
    groupShortName: 'ocdiag'
    enabled: true
    emailReceivers: [for (email, index) in diagnosticsContactEmails: { name: 'diagnostic-${index}', emailAddress: email, useCommonAlertSchema: true }]
  }
}

resource escalationActionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = if (!empty(escalationContactEmails)) {
  name: escalationActionGroupName
  location: 'global'
  properties: {
    groupShortName: 'ocescal'
    enabled: true
    emailReceivers: [for (email, index) in escalationContactEmails: { name: 'escalation-${index}', emailAddress: email, useCommonAlertSchema: true }]
  }
}

var diagnosticAlertActions = empty(diagnosticsContactEmails) ? { actionGroups: [] } : { actionGroups: [diagnosticsActionGroup.id] }
var ownerMetricAlertActions = empty(escalationContactEmails)
  ? []
  : [
      {
        actionGroupId: escalationActionGroup.id
      }
    ]

resource diskPressureAlert 'Microsoft.Insights/scheduledQueryRules@2023-12-01' = {
  name: 'openclaw-disk-pressure'
  kind: 'LogAlert'
  location: location
  properties: {
    displayName: 'OpenClaw disk pressure'
    description: 'The latest runtime probe reports disk usage at or above 85 percent.'
    enabled: true
    severity: 2
    scopes: [
      logAnalytics.id
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT30M'
    criteria: {
      allOf: [
        {
          query: 'Syslog | where Facility == "local6" and ProcessName == "openclaw-runtime-health-probe" | extend d = parse_json(SyslogMessage) | where d.event == "runtime_health_probe" | summarize arg_max(TimeGenerated, *) by Computer | where tobool(d.disk.pressure) == true'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    autoMitigate: true
    actions: diagnosticAlertActions
  }
}

resource capacityPressureAlert 'Microsoft.Insights/scheduledQueryRules@2023-12-01' = {
  name: 'openclaw-capacity-pressure'
  kind: 'LogAlert'
  location: location
  properties: {
    displayName: 'OpenClaw host capacity pressure'
    description: 'Two consecutive runtime probes report memory or load pressure.'
    enabled: true
    severity: 2
    scopes: [
      logAnalytics.id
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT30M'
    criteria: {
      allOf: [
        {
          query: 'Syslog | where Facility == "local6" and ProcessName == "openclaw-runtime-health-probe" | extend d = parse_json(SyslogMessage) | where d.event == "runtime_health_probe" | top 2 by TimeGenerated desc | summarize pressure=countif(tobool(d.capacity.pressure)) | where pressure == 2'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    autoMitigate: true
    actions: diagnosticAlertActions
  }
}

resource runtimeHealthProbeAlert 'Microsoft.Insights/scheduledQueryRules@2023-12-01' = {
  name: 'openclaw-runtime-health-probe-failed'
  kind: 'LogAlert'
  location: location
  properties: {
    displayName: 'OpenClaw runtime health probe unhealthy'
    description: 'Ralph has an unresolved maintenance incident or a persistent Gateway failure.'
    enabled: true
    severity: 1
    scopes: [
      logAnalytics.id
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT30M'
    criteria: {
      allOf: [
        {
          query: 'Syslog | where Facility == "local6" and ProcessName == "openclaw-runtime-health-probe" | extend d = parse_json(SyslogMessage) | where d.event == "runtime_health_probe" | top 2 by TimeGenerated desc | summarize arg_max(TimeGenerated, d), bad=countif(not(tobool(d.gateway.serviceOk)) or not(tobool(d.gateway.endpointOk)) or not(tobool(d.disk.metricsOk)) or not(tobool(d.capacity.memoryMetricsOk)) or not(tobool(d.capacity.loadMetricsOk))) | extend reason=tostring(d.maintenance) | where bad == 2 or (isnotempty(reason) and reason != "disk" and reason != "restart_pending")'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    autoMitigate: true
    actions: diagnosticAlertActions
  }
}

resource missingHealthAlert 'Microsoft.Insights/scheduledQueryRules@2023-12-01' = {
  name: 'openclaw-runtime-health-probe-missing'
  kind: 'LogAlert'
  location: location
  properties: {
    displayName: 'OpenClaw runtime health probe missing'
    description: 'No runtime health probe record has arrived for 50 minutes.'
    enabled: true
    severity: 1
    scopes: [
      logAnalytics.id
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT1H'
    criteria: {
      allOf: [
        {
          query: 'let LastProbe=toscalar(Syslog | where Facility == "local6" and ProcessName == "openclaw-runtime-health-probe" | extend d = parse_json(SyslogMessage) | where d.event == "runtime_health_probe" | summarize max(TimeGenerated)); print Missing=toint(iif(isnull(LastProbe) or LastProbe < ago(50m), 1, 0))'
          timeAggregation: 'Maximum'
          metricMeasureColumn: 'Missing'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    autoMitigate: true
    actions: diagnosticAlertActions
  }
}

resource vmAvailabilityAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'openclaw-vm-availability'
  location: 'global'
  properties: {
    description: 'Azure reports the VM unavailable for the five-minute evaluation window.'
    severity: 0
    enabled: true
    scopes: [
      vm.id
    ]
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          name: 'VmAvailability'
          metricNamespace: 'Microsoft.Compute/virtualMachines'
          metricName: 'VmAvailabilityMetric'
          operator: 'LessThan'
          timeAggregation: 'Maximum'
          criterionType: 'StaticThresholdCriterion'
          threshold: 1
          skipMetricValidation: false
        }
      ]
    }
    autoMitigate: true
    targetResourceType: 'Microsoft.Compute/virtualMachines'
    targetResourceRegion: location
    actions: ownerMetricAlertActions
  }
}

output workspaceName string = logAnalytics.name
