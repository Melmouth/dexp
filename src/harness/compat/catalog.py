"""Transport-free decorator registry for the recovered tool implementations."""


class ToolCatalog:
    def __init__(self, name):
        self.name = name
        self.tools = {}

    def tool(self, *args, **kwargs):
        def register(function):
            self.tools[function.__name__] = function
            return function
        return register

    def run(self, **kwargs):
        raise RuntimeError('Use the harness CLI or MCP adapter to serve these tools')
