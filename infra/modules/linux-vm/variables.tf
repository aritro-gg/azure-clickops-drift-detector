variable "name" {
  description = "Virtual machine name."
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

variable "subnet_id" {
  description = "Subnet resource ID."
  type        = string
}

variable "public_ip_id" {
  description = "Optional public IP resource ID."
  type        = string
  default     = null
}

variable "size" {
  description = "Azure VM size."
  type        = string
  default     = "Standard_B2s"
}

variable "admin_username" {
  description = "Local administrator username."
  type        = string
  default     = "azureadmin"
}

variable "admin_password" {
  description = "Local administrator password for password-based SSH login."
  type        = string
  sensitive   = true
}

variable "image" {
  description = "Marketplace image reference."
  type        = object({ publisher = string, offer = string, sku = string, version = string })
  default     = { publisher = "Canonical", offer = "0001-com-ubuntu-server-jammy", sku = "22_04-lts-gen2", version = "latest" }
}

variable "os_disk_size_gb" {
  description = "OS disk capacity in GB."
  type        = number
  default     = 64
}

variable "data_disk_sizes_gb" {
  description = "Extra managed disk sizes in GB."
  type        = list(number)
  default     = []
}

variable "zone" {
  description = "Optional availability zone."
  type        = string
  default     = null
}

variable "tags" {
  description = "Tags applied to resources."
  type        = map(string)
  default     = {}
}
