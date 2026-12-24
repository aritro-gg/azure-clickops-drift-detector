variable "prefix" {
  description = "Prefix used for network and resource group names."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "vnet_address_space" {
  description = "Address space for the virtual network."
  type        = list(string)
}

variable "subnet_address_prefix" {
  description = "CIDR prefix for the application subnet."
  type        = string
}

variable "admin_source_cidr" {
  description = "CIDR allowed to SSH to the Linux VM."
  type        = string
}

variable "tags" {
  description = "Tags applied to resources."
  type        = map(string)
  default     = {}
}
