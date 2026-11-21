"""A tool's result and errors, for the tools served over MCP (share, air)."""


class Result:
    def __init__(self, content, is_error=False, confirm=None):
        self.content = content          # text for the model
        self.is_error = is_error
        self.confirm = confirm          # a call held until the user confirms (air)


class ToolError(Exception):
    """A failure to report as the tool's result."""


class Tool:
    name = ""
    description = ""
    schema = {"type": "object", "properties": {}}
    summary = ""

    def run(self, args, ctx):
        raise NotImplementedError

    def call(self, args, ctx=None):
        """run(), with bad input and ToolError as error results."""
        if not isinstance(args, dict):
            return Result("The input must be a JSON object.", True)
        for req in self.schema.get("required", []):
            if req not in args:
                return Result("Missing %s." % req, True)
        try:
            return self.run(args, ctx)
        except ToolError as e:
            return Result(str(e), True)
