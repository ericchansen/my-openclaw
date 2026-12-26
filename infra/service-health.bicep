targetScope = 'resourceGroup'

resource escalation 'Microsoft.Insights/actionGroups@2023-01-01' existing = {
  name: 'ag-openclaw-escalation'
}

resource serviceHealth 'Microsoft.Insights/activityLogAlerts@2020-10-01' = {
  name: 'openclaw-service-health'
  location: 'global'
  properties: {
    enabled: true
    description: 'Service incidents and planned maintenance affecting the OpenClaw host and its Azure dependencies.'
    scopes: [subscription().id]
    condition: {
      allOf: [
        {
          field: 'category'
          equals: 'ServiceHealth'
        }
        {
          field: 'properties.incidentType'
          containsAny: [
            'Incident'
            'Maintenance'
          ]
        }
        {
          field: 'properties.impactedServices[*].ServiceName'
          containsAny: [
            'Virtual Machines'
            'Storage Accounts'
            'Virtual Network'
            'Azure DNS'
            'Azure Private Link'
            'Key Vault'
            'Azure Monitor'
            'Log Analytics'
          ]
        }
        {
          field: 'properties.impactedServices[*].ImpactedRegions[*].RegionName'
          containsAny: [
            'Central US'
            'Global'
          ]
        }
      ]
    }
    actions: {
      actionGroups: [
        {
          actionGroupId: escalation.id
        }
      ]
    }
  }
}
