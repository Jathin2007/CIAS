variable "region" {
  type    = string
  default = "ap-southeast-2"
}

variable "profile" {
  type    = string
  default = "rendergrid"
}

variable "bucket_name" {
  type        = string
  description = "Existing private bucket (set in terraform.tfvars, which is git-ignored)"
}

variable "admin_role_arn" {
  type        = string
  description = "The only principal allowed to assume the app role (the owner's admin role)"
}

variable "app_prefix" {
  type    = string
  default = "app/"
}
