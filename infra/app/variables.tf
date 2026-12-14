variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "project" {
  type    = string
  default = "hooseat"
}

variable "github_repository" {
  description = "owner/repo allowed to deploy via GitHub Actions OIDC."
  type        = string
  default     = "roshanmahesh/hooseat"
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}

variable "image_tag" {
  description = "Initial image tag for the task definition. CI registers new revisions after that."
  type        = string
  default     = "latest"
}

# Smallest sizes that run the app.
variable "task_cpu" {
  type    = number
  default = 256 # 0.25 vCPU
}

variable "task_memory" {
  type    = number
  default = 512 # MiB
}

variable "desired_count" {
  description = "API tasks. 2 so WebSocket fan-out across instances is exercised in production too."
  type        = number
  default     = 2
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "db_allocated_storage" {
  type    = number
  default = 20
}

variable "redis_node_type" {
  type    = string
  default = "cache.t4g.micro"
}
