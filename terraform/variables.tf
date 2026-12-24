variable "resource_group_name" {
  description = "Common Azure resource group name containing all resources required by Drift Detector."
  type        = string
  default     = "rg-driftwatch"
}

variable "location" {
  description = "Azure region for all regional Drift Detector resources."
  type        = string
  default     = "centralindia"
}

variable "app_name" {
  description = "Base name prefix for Container App, Environment, and Log Analytics."
  type        = string
  default     = "driftwatch"
}

variable "cosmos_account_name" {
  description = "Globally unique, lowercase Cosmos DB account name."
  type        = string
}

variable "container_image" {
  description = "Container image URL published to GHCR (or your private ACR)."
  type        = string
  default     = "ghcr.io/aritro-gg/azure-clickops-drift-detector:latest"
}

variable "monitored_subscription_id" {
  description = "Azure subscription ID monitored for drift."
  type        = string
}

variable "entra_tenant_id" {
  description = "Microsoft Entra tenant ID containing driftwatch-api and driftwatch-spa."
  type        = string
}

variable "entra_spa_client_id" {
  description = "Application (client) ID of the SPA registration (driftwatch-spa)."
  type        = string
}

variable "entra_api_client_id" {
  description = "Application (client) ID of the API registration (driftwatch-api)."
  type        = string
}

variable "entra_api_client_secret" {
  description = "Confidential client secret for driftwatch-api (used only for OBO)."
  type        = string
  sensitive   = true
}

variable "baseline_api_key" {
  description = "Shared secret for CI/CD baseline sync and import endpoints."
  type        = string
  sensitive   = true
}

variable "event_grid_webhook_key" {
  description = "Shared secret authenticating Event Grid webhook deliveries."
  type        = string
  sensitive   = true
}

variable "iac_principal_ids" {
  description = "Comma-separated Terraform SPN object IDs or client IDs."
  type        = string
  default     = ""
}

variable "tfstate_storage_account" {
  description = "Optional Azure Storage account name holding the remote .tfstate blob."
  type        = string
  default     = ""
}

variable "tfstate_container" {
  description = "Optional Azure Blob container name holding the remote .tfstate blob."
  type        = string
  default     = "tfstate"
}

variable "tfstate_blob_name" {
  description = "Optional blob name of the remote .tfstate file."
  type        = string
  default     = "terraform.tfstate"
}

variable "event_grid_system_topic_name" {
  description = "Name of the subscription Event Grid system topic inside the common resource group."
  type        = string
  default     = "eg-azure-drift-watch-prod"
}

variable "event_grid_subscription_name" {
  description = "Name of the Event Grid event subscription targeting this app."
  type        = string
  default     = "azure-drift-watch"
}

variable "tags" {
  description = "Common tags applied to all Drift Detector resources."
  type        = map(string)
  default = {
    app        = "driftwatch"
    managed_by = "terraform"
  }
}
