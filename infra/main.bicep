targetScope = 'resourceGroup'

@description('Azure region for the app and data account.')
param location string = resourceGroup().location

@description('Globally unique, lowercase Cosmos DB account name.')
@minLength(3)
@maxLength(44)
param cosmosAccountName string

@description('Container image published to a public registry, for example GHCR.')
param containerImage string

@description('Entra tenant containing the API and SPA registrations.')
param entraTenantId string

@description('SPA application (client) ID.')
param entraSpaClientId string

@description('API application (client) ID.')
param entraApiClientId string

@secure()
@description('Confidential credential for the API app registration, used only for OBO.')
param entraApiClientSecret string

@secure()
@description('Long random secret used by the Terraform pipeline to publish baselines.')
param baselineApiKey string

@secure()
@description('Long random secret used to authenticate Event Grid deliveries.')
param eventGridWebhookKey string

@description('Subscription whose changes this app monitors.')
param monitoredSubscriptionId string = subscription().subscriptionId

@description('Terraform principal object IDs or client IDs, comma-separated.')
param iacPrincipalIds string = ''

@description('Prefix for the Container Apps and Log Analytics resources.')
@minLength(2)
@maxLength(30)
param appName string = 'driftwatch'

resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: cosmosAccountName
  location: location
  properties: {
    databaseAccountOfferType: 'Standard'
    enableFreeTier: true
    consistencyPolicy: {
      defaultConsistencyLevel: 'Session'
    }
    locations: [
      {
        locationName: location
        failoverPriority: 0
        isZoneRedundant: false
      }
    ]
  }
}

resource cosmosDatabase 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmos
  name: 'driftwatch'
  properties: {
    resource: {
      id: 'driftwatch'
    }
    options: {
      throughput: 400
    }
  }
}

resource cosmosContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDatabase
  name: 'records'
  properties: {
    resource: {
      id: 'records'
      partitionKey: {
        paths: [
          '/partition_key'
        ]
        kind: 'Hash'
        version: 2
      }
    }
  }
}

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${appName}-logs'
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

resource managedEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${appName}-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
        minimumCount: 0
        maximumCount: 0
      }
    ]
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: appName
  location: location
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    managedEnvironmentId: managedEnvironment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
      secrets: [
        {
          name: 'entra-api-client-secret'
          value: entraApiClientSecret
        }
        {
          name: 'baseline-api-key'
          value: baselineApiKey
        }
        {
          name: 'event-grid-webhook-key'
          value: eventGridWebhookKey
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'driftwatch'
          image: containerImage
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: [
            {
              name: 'ENTRA_TENANT_ID'
              value: entraTenantId
            }
            {
              name: 'ENTRA_SPA_CLIENT_ID'
              value: entraSpaClientId
            }
            {
              name: 'ENTRA_API_CLIENT_ID'
              value: entraApiClientId
            }
            {
              name: 'ENTRA_API_SCOPE'
              value: 'api://${entraApiClientId}/access_as_user'
            }
            {
              name: 'ENTRA_API_CLIENT_SECRET'
              secretRef: 'entra-api-client-secret'
            }
            {
              name: 'BASELINE_API_KEY'
              secretRef: 'baseline-api-key'
            }
            {
              name: 'EVENT_GRID_WEBHOOK_KEY'
              secretRef: 'event-grid-webhook-key'
            }
            {
              name: 'AZURE_SUBSCRIPTION_IDS'
              value: monitoredSubscriptionId
            }
            {
              name: 'COSMOS_ENDPOINT'
              value: cosmos.properties.documentEndpoint
            }
            {
              name: 'COSMOS_DATABASE'
              value: 'driftwatch'
            }
            {
              name: 'COSMOS_CONTAINER'
              value: 'records'
            }
            {
              name: 'IAC_PRINCIPAL_IDS'
              value: iacPrincipalIds
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
        rules: [
          {
            name: 'http-requests'
            http: {
              metadata: {
                concurrentRequests: '10'
              }
            }
          }
        ]
      }
    }
  }
  dependsOn: [
    cosmosContainer
  ]
}

resource cosmosDataRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, app.id, '00000000-0000-0000-0000-000000000002')
  properties: {
    principalId: app.identity.principalId
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    scope: cosmos.id
  }
}

output appUrl string = 'https://${app.properties.configuration.ingress.fqdn}'
output appIdentityPrincipalId string = app.identity.principalId
output cosmosEndpoint string = cosmos.properties.documentEndpoint
