"""The zenpilot sidebar's chat engine: an agent loop over the same tools the MCP server serves, in-process.

main: `zenpilot chat-engine`, the socket server the native host talks to. loop: the agent loop.
providers: Claude and OpenAI-compatible models. storage: encrypted chats. terminal: `zenpilot chat`.
"""


def serve() -> int:
    """`zenpilot chat-engine`: one engine per user, serving the native host until idle (main.serve)."""
    from .main import serve as run

    return run()
