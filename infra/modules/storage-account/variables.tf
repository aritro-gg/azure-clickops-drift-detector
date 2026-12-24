variable "name" {
  description = "Globally unique storage account name."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.name))
    error_message = "Storage account name must be 3-24 lowercase letters or digits."
  }
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Existing resource group name."
  type        = string
}

variable "replication_type" {
  description = "Storage replication type."
  type        = string
  default     = "LRS"
}

variable "containers" {
  description = "Private blob container names."
  type        = list(string)
  default     = []

  validation {
    condition = length(distinct(var.containers)) == length(var.containers) && alltrue([
      for name in var.containers : length(name) >= 3 && length(name) <= 63 &&
      can(regex("^[a-z0-9]+(-[a-z0-9]+)*$", name))
    ])
    error_message = "Container names must be 3-63 lowercase letters, numbers, or single hyphens between alphanumeric groups."
  }
}

variable "tags" {
  description = "Tags applied to resources."
  type        = map(string)
  default     = {}
}
