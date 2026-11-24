# Single use approvals for the two write tools.
# A person approves a proposal, which marks one record as approved.
# A write tool then uses that record up with one conditional update, so one approval allows one action.
# The expiry field is also the time to live field: expired records are removed by DynamoDB (with a delay),
# and the tools check the expiry themselves.

resource "aws_dynamodb_table" "approvals" {
  name         = "guarded-on-call-approvals"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "approval_id"

  attribute {
    name = "approval_id"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

output "approvals_table_name" {
  value = aws_dynamodb_table.approvals.name
}
