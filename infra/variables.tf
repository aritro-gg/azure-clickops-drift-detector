variable "subscription_id" {
  description = "Azure subscription ID used for this deployment."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$", var.subscription_id))
    error_message = "subscription_id must be a valid Azure subscription GUID."
  }
}

variable "location" {
  description = "Azure region for all resources."
  type        = string
  default     = "centralindia"
}

variable "prefix" {
  description = "Lowercase alphanumeric prefix for resource names."
  type        = string
  default     = "cbpoc"

  validation {
    condition     = can(regex("^[a-z0-9]{3,10}$", var.prefix))
    error_message = "The prefix must be 3-10 lowercase letters or numbers."
  }
}

variable "vnet_address_space" {
  description = "Address space for the virtual network."
  type        = list(string)
  default     = ["10.20.0.0/16"]
}

variable "subnet_address_prefix" {
  description = "CIDR prefix for the application subnet."
  type        = string
  default     = "10.20.1.0/24"
}

variable "vm_size" {
  description = "Azure size for the Linux VM."
  type        = string
  default     = "Standard_B2as_v2"
}

variable "admin_username" {
  description = "Administrator username for the Linux VM."
  type        = string
  default     = "labadmin"
}

variable "linux_admin_password" {
  description = "Linux VM administrator password; provide via TF_VAR_linux_admin_password (pipeline secret variable)."
  type        = string
  sensitive   = true

  validation {
    condition = length(var.linux_admin_password) >= 12 && length(compact([
      can(regex("[a-z]", var.linux_admin_password)) ? "lower" : "",
      can(regex("[A-Z]", var.linux_admin_password)) ? "upper" : "",
      can(regex("[0-9]", var.linux_admin_password)) ? "digit" : "",
      can(regex("[^A-Za-z0-9]", var.linux_admin_password)) ? "symbol" : ""
    ])) >= 3
    error_message = "The Linux administrator password must be at least 12 characters and use at least three character types."
  }
}

variable "admin_source_cidr" {
  description = "CIDR allowed to SSH to the Linux VM. Replace the loopback default with your trusted public IP/CIDR."
  type        = string
  default     = "127.0.0.1/32"

  validation {
    condition     = can(cidrhost(var.admin_source_cidr, 0))
    error_message = "admin_source_cidr must be a valid IPv4 or IPv6 CIDR."
  }
}

variable "windows_vm_size" {
  description = "Azure size for the Windows VM."
  type        = string
  default     = "Standard_B2as_v2"
}

variable "windows_admin_username" {
  description = "Administrator username for the Windows VM."
  type        = string
  default     = "labadmin"
}

variable "windows_admin_password" {
  description = "Windows VM administrator password; provide via TF_VAR_windows_admin_password (pipeline secret variable)."
  type        = string
  sensitive   = true

  validation {
    condition = length(var.windows_admin_password) >= 12 && length(compact([
      can(regex("[a-z]", var.windows_admin_password)) ? "lower" : "",
      can(regex("[A-Z]", var.windows_admin_password)) ? "upper" : "",
      can(regex("[0-9]", var.windows_admin_password)) ? "digit" : "",
      can(regex("[^A-Za-z0-9]", var.windows_admin_password)) ? "symbol" : ""
    ])) >= 3
    error_message = "The Windows administrator password must be at least 12 characters and use at least three character types."
  }
}

variable "storage_account_name" {
  description = "Optional globally unique storage account name. When null, a name is derived from prefix and subscription ID."
  type        = string
  default     = null

  validation {
    condition     = var.storage_account_name == null || can(regex("^[a-z0-9]{3,24}$", var.storage_account_name))
    error_message = "A supplied storage account name must contain 3-24 lowercase letters or numbers."
  }
}

variable "storage_replication_type" {
  description = "Storage account replication type."
  type        = string
  default     = "LRS"
}

variable "storage_containers" {
  description = "Private blob containers to create in the storage account."
  type        = list(string)
  default     = []
}
