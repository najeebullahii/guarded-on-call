# The Gemini API key for the agents (free tier).
# Terraform creates the parameter so that it is tracked and removed with the rest
# of the project. The real value is set by hand at the terminal and is never written
# in the repository. Terraform never overwrites it, because the value is ignored.
resource "aws_ssm_parameter" "gemini_api_key" {
  name        = "/guarded-on-call/gemini-api-key"
  description = "Gemini API key for the agents (free tier). The value is set by hand."
  type        = "SecureString"
  value       = "set-by-hand"

  lifecycle {
    ignore_changes = [value]
  }
}
