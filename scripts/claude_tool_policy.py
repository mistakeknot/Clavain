"""Attempt-local admission policy for governed Claude tools.

A tool admitted by the host still needs Claude's native permission decision.
Only a matching execution-completion callback clears an admission. Native
pre-execution refusal leaves it outstanding, so a later tool cannot run.
"""

DENIAL_CODES = {"permission_denied", "policy_denied", "policy_violation", "forbidden", "403"}
# The governed worker may use these tools, subject to native permission rules.
# A future narrower profile can supply its own subset at this boundary.
SYNCHRONOUS_TOOLS = frozenset({"Bash", "Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit"})
READ_SEARCH_TOOLS = frozenset({"Read", "Glob", "Grep"})


class ToolPolicyError(Exception):
    """The attempt cannot safely admit more tools."""


class ToolPermissionDenied(ToolPolicyError):
    """A native permission refusal or a terminal refusal by the shared policy."""


class ToolPolicy:
    def __init__(self, allowed_tools=SYNCHRONOUS_TOOLS):
        self.allowed_tools = allowed_tools
        self.active_tool = None
        self.requested_tools = set()
        self.completed_tools = set()

    def validate_request(self, tool_id, tool_name, tool_input):
        if not isinstance(tool_name, str) or not tool_name or not isinstance(tool_input, dict):
            raise ToolPolicyError("invalid tool admission request")
        if tool_name not in self.allowed_tools or tool_input.get("run_in_background") is True:
            raise ToolPermissionDenied("tool is outside synchronous execution policy")
        if tool_id in self.requested_tools:
            raise ToolPolicyError("duplicate tool admission request")
        self.requested_tools.add(tool_id)

    def admit(self, tool_id):
        if self.active_tool is not None:
            raise ToolPolicyError("previous tool has no execution completion")
        self.active_tool = tool_id

    def complete(self, tool_id):
        if tool_id != self.active_tool:
            raise ToolPolicyError("unexpected tool completion")
        self.completed_tools.add(tool_id)
        self.active_tool = None

    def unconfirmed_error(self, event):
        # Native pre-execution refusals may arrive as a text-only tool result.
        # An ordinary execution failure has a matching completion callback.
        return any(block.get("is_error") is True and
                   block.get("tool_use_id") not in self.completed_tools
                   for block in _tool_results(event))


def _denial_code(value):
    if isinstance(value, dict):
        return any(str(value.get(key, "")) in DENIAL_CODES for key in ("code", "type", "status"))
    return isinstance(value, str) and value in DENIAL_CODES


def _tool_results(event):
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if event.get("type") == "user" and isinstance(content, list):
        yield from (block for block in content
                    if isinstance(block, dict) and block.get("type") == "tool_result")


def permission_denied(event):
    """Recognize structured provider evidence, without searching tool or model text."""
    kind = event.get("type")
    if kind == "result" and isinstance(event.get("permission_denials"), list):
        if event["permission_denials"]:
            return True
    if kind in {"assistant", "error", "result"} and _denial_code(event.get("error")):
        return True
    if kind != "user":
        return False
    result = event.get("tool_use_result")
    if _denial_code(result) or (isinstance(result, dict) and _denial_code(result.get("error"))):
        return True
    return any(block.get("is_error") is True and (_denial_code(block) or _denial_code(block.get("error")))
               for block in _tool_results(event))
