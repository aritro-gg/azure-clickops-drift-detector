variable "name" {
  description = "Azure resource name."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Existing resource group name."
  type        = string
}

variable "rules" {
  description = "Security rules, each with a unique name."
  type = list(object({
    name                       = string
    priority                   = number
    direction                  = optional(string, "Inbound")
    access                     = optional(string, "Allow")
    protocol                   = optional(string, "Tcp")
    source_port_range          = optional(string, "*")
    destination_port_range     = string
    source_address_prefix      = optional(string, "*")
    destination_address_prefix = optional(string, "*")
  }))
  default = []

  validation {
    condition     = length(distinct([for rule in var.rules : rule.name])) == length(var.rules)
    error_message = "NSG rule names must be unique."
  }

  validation {
    condition = alltrue([
      for rule in var.rules : rule.priority >= 100 && rule.priority <= 4096
    ])
    error_message = "NSG rule priorities must be between 100 and 4096."
  }

  validation {
    condition = length(distinct([
      for rule in var.rules : "${rule.direction}-${rule.priority}"
    ])) == length(var.rules)
    error_message = "NSG rule priorities must be unique within each direction."
  }

  validation {
    condition = alltrue([
      for rule in var.rules : contains(["Inbound", "Outbound"], rule.direction)
    ])
    error_message = "NSG rule direction must be Inbound or Outbound."
  }

  validation {
    condition = alltrue([
      for rule in var.rules : contains(["Allow", "Deny"], rule.access)
    ])
    error_message = "NSG rule access must be Allow or Deny."
  }

  validation {
    condition = alltrue([
      for rule in var.rules : contains(["Tcp", "Udp", "Icmp", "Esp", "Ah", "*"], rule.protocol)
    ])
    error_message = "NSG rule protocol must be Tcp, Udp, Icmp, Esp, Ah, or *."
  }
}

variable "tags" {
  description = "Tags applied to resources."
  type        = map(string)
  default     = {}
}
