variable "prefix" {
  description = "Prefix used for VM names."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group name."
  type        = string
}

variable "subnet_id" {
  description = "Subnet ID for VM NICs."
  type        = string
}

variable "linux_public_ip_id" {
  description = "Public IP ID attached to the Linux VM."
  type        = string
}

variable "linux_vm_size" {
  description = "Azure size for the Linux VM."
  type        = string
}

variable "linux_admin_username" {
  description = "Administrator username for the Linux VM."
  type        = string
}

variable "linux_admin_password" {
  description = "Administrator password for the Linux VM."
  type        = string
  sensitive   = true
}

variable "windows_vm_size" {
  description = "Azure size for the Windows VM."
  type        = string
}

variable "windows_admin_username" {
  description = "Administrator username for the Windows VM."
  type        = string
}

variable "windows_admin_password" {
  description = "Administrator password for the Windows VM."
  type        = string
  sensitive   = true
}

variable "tags" {
  description = "Tags applied to VMs."
  type        = map(string)
  default     = {}
}
