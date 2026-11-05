variable "region" {
  type    = string
  default = "us-east-1"
}

variable "github_subject_prefix" {
  type        = string
  description = "How GitHub names this repository in OIDC subjects: owner and repository with their numeric IDs"
  default     = "repo:najeebullahii@224866640/guarded-on-call@1442880831"
}