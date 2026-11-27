# The agent role may invoke the approval function and nothing else new.
# The approval gate (trusted code, never the model) uses this to ask for an approval and to read its status.
# The role still has no permission on the approvals table, and approving needs the secret token that only the
# push to the person's phone carries, so the agent can ask but can never approve.

data "aws_iam_policy_document" "agent_approvals" {
  statement {
    sid       = "InvokeTheApprovalFunctionOnly"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.approvals.arn]
  }
}

resource "aws_iam_role_policy" "agent_approvals" {
  name   = "agent-approvals"
  role   = aws_iam_role.agent.id
  policy = data.aws_iam_policy_document.agent_approvals.json
}
