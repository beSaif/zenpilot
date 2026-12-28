"""Model providers for the chat's agent loop: Claude (Anthropic SDK), OpenAI-compatible endpoints, Claude Code
(the user's Claude subscription), and a scripted one.

Each keeps its own conversation in its API's format, so thinking blocks and tool calls go back
exactly as they came. The loop sees only Reply, Call and Result. Claude Code runs its own loop, so it
gets the loop's tool runner instead (ClaudeCode.run).
"""

import asyncio
import base64
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field

DEFAULT_MODEL = "claude-sonnet-5-5"
MODELS = {"claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-opus-5-5": "Claude Opus 5.5"}
# $ per million tokens: input, output, cache read. A 5-minute cache write costs 1.25x input.
PRICES = {"claude-sonnet-5-5": (2.0, 10.0, 0.10), "claude-opus-5-5": (4.0, 20.0, 0.20)}
CACHE_WRITE = 1.25
OPENAI_URL = "https://api.openai.com/v1"
BASE_URLS = {"openai": OPENAI_URL, "openrouter": "https://openrouter.ai/api/v1"}  # others: LM Studio, Ollama, ...
MAX_TOKENS = 64_000
# Old tool results are cleared once the prompt grows past this, keeping the latest KEEP_RESULTS.
CLEAR_AT_TOKENS = 40_000
KEEP_RESULTS = 4
CLEARED = "[older tool result cleared to save context; read the page again if you need it]"


class ProviderError(Exception):
    pass


@dataclass
class Usage:
    input: int = 0  # uncached input tokens
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def __iadd__(self, other: "Usage") -> "Usage":
        self.input += other.input
        self.output += other.output
        self.cache_read += other.cache_read
        self.cache_write += other.cache_write
        return self

    @property
    def tokens_in(self) -> int:
        return self.input + self.cache_read + self.cache_write


def cost(model: str, usage: Usage) -> float | None:
    """What the usage cost in dollars, or None for a model without a known price (local, or not in PRICES)."""
    price = PRICES.get(model)
    if price is None:
        return None
    inp, out, read = price
    return (
        usage.input * inp + usage.cache_write * inp * CACHE_WRITE + usage.cache_read * read + usage.output * out
    ) / 1e6


@dataclass
class Call:
    id: str
    name: str
    input: dict


@dataclass
class Reply:
    text: str
    calls: list[Call]
    usage: Usage
    stop: str  # end_turn, tool_use, max_tokens, refusal


@dataclass
class Result:
    """A tool's answer to a Call: text, and JPEG screenshots as bytes."""

    id: str
    parts: list[str | bytes]
    error: bool = False

    @property
    def text(self) -> str:
        return "\n".join(p for p in self.parts if isinstance(p, str))


class Anthropic:
    """Claude through the Anthropic API, with prompt caching on the tools and system prompt and the
    conversation, and old tool results cleared by the API (context editing), so the history stays append-only."""

    name = "anthropic"

    def __init__(self, key: str | None, model: str = DEFAULT_MODEL, effort: str = "medium", client=None):
        if client is None:
            import anthropic

            client = anthropic.AsyncAnthropic(api_key=key)
        self.client, self.model, self.effort = client, model, effort
        self.messages: list[dict] = []

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def request(self, system: str, tools: list[dict]) -> dict:
        cached = {"type": "ephemeral"}
        params = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            # Tools come before the system prompt, so this breakpoint caches both; the top-level one the conversation.
            "system": [{"type": "text", "text": system, "cache_control": cached}],
            "tools": tools,
            "messages": self.messages,
            "cache_control": cached,
            "output_config": {"effort": self.effort},
            "betas": ["context-management-2025-06-27"],
            "context_management": {
                "edits": [
                    {
                        "type": "clear_tool_uses_20250919",
                        "trigger": {"type": "input_tokens", "value": CLEAR_AT_TOKENS},
                        "keep": {"type": "tool_uses", "value": KEEP_RESULTS},
                        "clear_at_least": {"type": "input_tokens", "value": 10_000},
                    }
                ]
            },
        }
        if self.model in MODELS:  # a declined request is run again on a fallback model, within the same call
            params["betas"].append("server-side-fallback-2026-07-01")
            params["fallbacks"] = "default"
        return params

    async def reply(self, system: str, tools: list[dict], on_text: Callable[[str], None]) -> Reply:
        import anthropic

        try:
            async with self.client.beta.messages.stream(**self.request(system, tools)) as stream:
                async for event in stream:
                    if event.type == "text":
                        on_text(event.text)
                final = await stream.get_final_message()
        except anthropic.AuthenticationError:
            raise ProviderError("The Anthropic API key was refused. Check it in the settings.") from None
        except anthropic.RateLimitError:
            raise ProviderError("The Anthropic API is rate limiting this key. Try again in a minute.") from None
        except anthropic.APIStatusError as e:
            raise ProviderError(f"The Anthropic API said: {e.message}") from None
        except anthropic.APIConnectionError:
            raise ProviderError("Couldn't reach the Anthropic API. Check the connection.") from None
        # Everything goes back as it came: thinking blocks are tied to this conversation.
        self.messages.append({"role": "assistant", "content": final.content})
        u = final.usage
        usage = Usage(
            u.input_tokens or 0,
            u.output_tokens or 0,
            u.cache_read_input_tokens or 0,
            u.cache_creation_input_tokens or 0,
        )
        calls = [Call(b.id, b.name, dict(b.input or {})) for b in final.content if b.type == "tool_use"]
        text = "".join(b.text for b in final.content if b.type == "text")
        return Reply(text, calls, usage, final.stop_reason or "end_turn")

    def add_results(self, results: list[Result]) -> None:
        blocks = []
        for r in results:
            content = []
            for p in r.parts:
                if isinstance(p, bytes):
                    data = base64.b64encode(p).decode()
                    content.append(
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}
                    )
                elif p:
                    content.append({"type": "text", "text": p})
            block = {
                "type": "tool_result",
                "tool_use_id": r.id,
                "content": content or [{"type": "text", "text": "(empty)"}],
            }
            if r.error:
                block["is_error"] = True
            blocks.append(block)
        self.messages.append({"role": "user", "content": blocks})  # all results of one turn in one message


class OpenAI:
    """An OpenAI-compatible chat completions endpoint: OpenAI, OpenRouter, LM Studio, Ollama (base_url)."""

    name = "openai"

    def __init__(self, key: str | None, model: str, base_url: str | None = None, client=None):
        import httpx2

        self.key, self.model = key, model
        self.base_url = (base_url or OPENAI_URL).rstrip("/")
        self.client = client or httpx2.AsyncClient(timeout=300)
        self.messages: list[dict] = []
        self._shots: list[dict] = []  # the user messages carrying screenshots

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    async def reply(self, system: str, tools: list[dict], on_text: Callable[[str], None]) -> Reply:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *self.messages],
            "tools": [
                {
                    "type": "function",
                    "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]},
                }
                for t in tools
            ],
        }
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        try:
            r = await self.client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        except Exception as e:  # httpx2's transport errors
            raise ProviderError(f"Couldn't reach {self.base_url}: {e}") from None
        if r.status_code >= 400:
            raise ProviderError(f"{self.base_url} said {r.status_code}: {r.text[:300]}")
        data = r.json()
        choice = data["choices"][0]
        msg = choice["message"]
        self.messages.append({k: msg[k] for k in ("role", "content", "tool_calls") if msg.get(k) is not None})
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except ValueError:
                args = {"_unparsed": tc["function"].get("arguments")}
            calls.append(Call(tc["id"], tc["function"]["name"], args if isinstance(args, dict) else {}))
        if text := msg.get("content") or "":
            on_text(text)
        u = data.get("usage") or {}
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        usage = Usage((u.get("prompt_tokens") or 0) - cached, u.get("completion_tokens") or 0, cached, 0)
        stop = {"tool_calls": "tool_use", "length": "max_tokens", "content_filter": "refusal"}
        return Reply(text, calls, usage, stop.get(choice.get("finish_reason"), "end_turn"))

    def add_results(self, results: list[Result]) -> None:
        shots = []
        for r in results:
            text = r.text or "(empty)"
            self.messages.append(
                {"role": "tool", "tool_call_id": r.id, "content": ("Error: " if r.error else "") + text}
            )
            shots += [p for p in r.parts if isinstance(p, bytes)]
        if shots:  # tool messages can't carry images: they follow as the user's
            content = [{"type": "text", "text": "The screenshot from the tool call above:"}]
            content += [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(s).decode()}}
                for s in shots
            ]
            self.messages.append({"role": "user", "content": content})
            self._shots.append(self.messages[-1])
        self._clear()

    def _clear(self) -> None:
        """Clear old tool results in batches, so a cached prompt prefix survives between clearings."""
        tools = [m for m in self.messages if m["role"] == "tool" and m["content"] != CLEARED]
        if len(tools) <= KEEP_RESULTS * 3:
            return
        keep_from = next(i for i, m in enumerate(self.messages) if m is tools[-KEEP_RESULTS])
        for m in self.messages[:keep_from]:
            if m["role"] == "tool":
                m["content"] = CLEARED
            elif any(m is s for s in self._shots):
                m["content"] = "[an older screenshot, cleared]"
        self._shots = [s for s in self._shots if not isinstance(s["content"], str)]


@dataclass
class Scripted:
    """Plays a script instead of a model, for tests and the scripted bench: each item is one reply.

    An item is {"text": ..., "tools": [{"name", "input"}], "usage": {...}}, or a function of the latest
    tool results' text that returns one. Once the script runs out, the turn ends.
    """

    script: list
    model: str = "scripted"
    name: str = "scripted"
    users: list[str] = field(default_factory=list)
    results: list[list[Result]] = field(default_factory=list)
    _n: int = 0

    def add_user(self, text: str) -> None:
        self.users.append(text)

    async def reply(self, system: str, tools: list[dict], on_text: Callable[[str], None]) -> Reply:
        if not self.script:
            return Reply("", [], Usage(), "end_turn")
        item = self.script.pop(0)
        if callable(item):
            item = item("\n".join(r.text for r in self.results[-1]) if self.results else "")
        calls = []
        for t in item.get("tools", []):
            self._n += 1
            calls.append(Call(f"s{self._n}", t["name"], dict(t.get("input", {}))))
        if item.get("text"):
            on_text(item["text"])
        return Reply(item.get("text", ""), calls, Usage(**item.get("usage", {})), "tool_use" if calls else "end_turn")

    def add_results(self, results: list[Result]) -> None:
        self.results.append(results)


CLAUDE_PATHS = ("~/.local/bin/claude", "~/.claude/local/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude")
NO_CLAUDE = (
    "Claude Code isn't installed, or zenpilot can't find its `claude` command. Install it from "
    "https://claude.com/claude-code and run `claude` once to log in, or pick another provider."
)


def find_claude() -> str | None:
    """The user's own `claude` command (not the SDK's bundled copy): it has their login."""
    found = shutil.which("claude")
    paths = [found] if found else []
    paths += [os.path.expanduser(p) for p in CLAUDE_PATHS]  # a Dock-launched Zen gives the host a short PATH
    return next((p for p in paths if os.access(p, os.X_OK)), None)


class ClaudeCode:
    """Claude on the user's Claude subscription, through their logged-in `claude` CLI (Claude Agent SDK).

    Claude Code runs the agent loop; zenpilot's tools are in-process SDK MCP tools that call back into
    the chat's loop, so the effect gate, approvals, step cap and Stop apply as with the other providers.
    It has no dollar cost to show (the subscription pays), so cost() is None for it.
    """

    name = "claude-code"
    runs_tools = True
    SERVER = "zenpilot"

    def __init__(self, model: str = DEFAULT_MODEL, cli: str | None = None):
        self.cli = cli or find_claude()
        if not self.cli:
            raise ProviderError(NO_CLAUDE)
        self.model = model
        self.session: str | None = None  # Claude Code's session, resumed at the next turn
        self.pending: list[str] = []
        self.cwd = tempfile.mkdtemp(prefix="zenpilot-chat-")  # its session files and nothing of the user's

    def add_user(self, text: str) -> None:
        self.pending.append(text)

    def options(self, system: str, tools: list[dict], run_tool):
        import claude_agent_sdk as sdk

        def handler(name: str):
            async def call(args: dict) -> dict:
                r: Result = await run_tool(name, dict(args or {}))
                content = [
                    {"type": "image", "data": base64.b64encode(p).decode(), "mimeType": "image/jpeg"}
                    if isinstance(p, bytes)
                    else {"type": "text", "text": p}
                    for p in r.parts
                    if p
                ]
                return {"content": content or [{"type": "text", "text": "(empty)"}], "is_error": r.error}

            return call

        mcp_tools = [sdk.tool(t["name"], t["description"], t["input_schema"])(handler(t["name"])) for t in tools]
        server = sdk.create_sdk_mcp_server(self.SERVER, tools=mcp_tools)
        return sdk.ClaudeAgentOptions(
            system_prompt=system,
            model=self.model,
            cli_path=self.cli,
            cwd=self.cwd,
            tools=[],  # none of Claude Code's own (Bash, Read, ...): only zenpilot's
            mcp_servers={self.SERVER: server},
            strict_mcp_config=True,
            setting_sources=[],
            allowed_tools=[f"mcp__{self.SERVER}__{t['name']}" for t in tools],
            permission_mode="dontAsk",
            resume=self.session,
            env={"ANTHROPIC_API_KEY": ""},  # the subscription, even when the environment has an API key
            max_buffer_size=64 * 1024 * 1024,  # screenshots
        )

    async def run(self, system: str, tools: list[dict], on_text: Callable[[str], None], run_tool, halted) -> Usage:
        """Run one task: Claude Code calls run_tool(name, args) -> Result for each tool. halted() says the loop
        wants it to end (Stop or a cap), and the turn is interrupted. Returns the tokens used."""
        try:
            import claude_agent_sdk as sdk
        except ImportError:
            raise ProviderError("This zenpilot has no Claude Code support (zenpilot[claude-code]).") from None
        prompt, self.pending = "\n\n".join(self.pending), []
        usage, interrupted = Usage(), False

        async def watch(client) -> None:  # a Stop while the model writes interrupts it now, not at its next message
            nonlocal interrupted
            while not halted():
                await asyncio.sleep(0.3)
            if not interrupted:
                interrupted = True
                await client.interrupt()

        try:
            async with sdk.ClaudeSDKClient(options=self.options(system, tools, run_tool)) as client:
                await client.query(prompt)
                watcher = asyncio.create_task(watch(client))
                try:
                    async for msg in client.receive_response():
                        if isinstance(msg, sdk.AssistantMessage):
                            if msg.error:
                                raise ProviderError(_claude_error(msg.error))
                            for block in msg.content:
                                if isinstance(block, sdk.TextBlock) and block.text:
                                    on_text(block.text)
                        elif isinstance(msg, sdk.ResultMessage):
                            self.session = msg.session_id or self.session
                            u = msg.usage or {}
                            usage = Usage(
                                u.get("input_tokens") or 0,
                                u.get("output_tokens") or 0,
                                u.get("cache_read_input_tokens") or 0,
                                u.get("cache_creation_input_tokens") or 0,
                            )
                            if msg.is_error and not halted():
                                raise ProviderError(f"Claude Code said: {msg.result or msg.subtype}")
                        if halted() and not interrupted:
                            interrupted = True
                            await client.interrupt()
                finally:
                    watcher.cancel()
        except sdk.CLINotFoundError:
            raise ProviderError(NO_CLAUDE) from None
        except (sdk.ProcessError, sdk.CLIConnectionError, sdk.CLIJSONDecodeError) as e:
            raise ProviderError(f"Claude Code stopped: {e}") from None
        return usage


def _claude_error(code: str) -> str:
    if code in ("authentication_failed", "billing_error"):
        return "Claude Code isn't logged in to a Claude plan. Run `claude` in a terminal and log in, then try again."
    if code == "rate_limit":
        return "Your Claude plan's usage limit is reached for now. Try again later, or pick another provider."
    return f"Claude Code said: {code}"


def make(settings: dict, keys: dict):
    """The provider the settings name, with its key. ProviderError("no_key") if it needs one that isn't there."""
    provider, model, base_url = settings.get("provider") or "anthropic", settings.get("model"), settings.get("base_url")
    if provider == "anthropic":
        if not keys.get("anthropic"):
            raise ProviderError("no_key")
        return Anthropic(keys["anthropic"], model or DEFAULT_MODEL)
    if provider == "claude-code":  # no key: the user's Claude login
        return ClaudeCode(model if model in MODELS else DEFAULT_MODEL)
    url = (base_url or OPENAI_URL).rstrip("/")
    local = not any(url == u for u in BASE_URLS.values())  # LM Studio, Ollama: no key
    if not keys.get("openai") and not local:
        raise ProviderError("no_key")
    if not model:
        raise ProviderError("Pick a model for this endpoint in the settings.")
    return OpenAI(keys.get("openai"), model, base_url)
