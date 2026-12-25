"""MCP stdio server with a detached "agent task" runner for llama.cpp.

start_task() spawns a separate worker process (this same file, run with
--worker <job_id>). The worker runs an automated chat against
/v1/chat/completions, executes every tool call the LLM makes through the
llama.cpp server's POST /tools endpoint, and feeds the results back until the
LLM answers without requesting a tool. State is kept in a JSON file per job, so
it survives MCP server restarts.
"""
import sys
sys.dont_write_bytecode = True
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("llms")

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
BASE_URL = os.environ.get("LLAMA_BASE_URL", "http://172.17.0.1:8080").rstrip("/")
CHAT_ENDPOINT = f"{BASE_URL}/v1/chat/completions"
TOOLS_ENDPOINT = f"{BASE_URL}/tools"
MODEL = os.environ.get("LLAMA_MODEL")  # only needed in llama.cpp router mode

# Timeout for a single HTTP request (one LLM generation or one tool call)
REQUEST_TIMEOUT = float(os.environ.get("LLAMA_TIMEOUT", "600"))
MAX_STEPS = int(os.environ.get("TASK_MAX_STEPS", "30"))
MAX_TOOL_OUTPUT = int(os.environ.get("TASK_MAX_TOOL_OUTPUT", "20000"))  # chars
# llama.cpp lists MCP tools as "<server>_<tool>" (e.g. llms_start_task). Hide this
# server's own tools from the sub-agent so it cannot spawn tasks recursively.
# Both are comma separated; override via env if your server name differs.
EXCLUDE_PREFIXES = tuple(
    t.strip() for t in os.environ.get("TASK_EXCLUDE_PREFIXES", "llms_").split(",") if t.strip()
)
EXCLUDE_TOOLS = {
    t.strip() for t in os.environ.get("TASK_EXCLUDE_TOOLS", "").split(",") if t.strip()
}

# Must be on a volume that persists across MCP server restarts / containers
JOBS_DIR = Path(os.environ.get("JOBS_DIR", "/tmp/llms_jobs"))

SYSTEM_PROMPT = os.environ.get(
    "TASK_SYSTEM_PROMPT",
    "You are an autonomous agent. Use the available tools to complete the task. "
    "When you are done, reply with a concise final answer and no tool call.",
)

# ask_qwen (synchronous): total time budget so the MCP call returns in time
ASK_TIMEOUT = float(os.environ.get("ASK_TIMEOUT", "120"))
ASK_MAX_STEPS = int(os.environ.get("ASK_MAX_STEPS", "10"))
ASK_SYSTEM_PROMPT = os.environ.get(
    "ASK_SYSTEM_PROMPT",
    "You are a helpful assistant. Answer precisely and concisely. "
    "Use tools only when they are needed.",
)

HEADERS = {"Content-Type": "application/json", "Accept": "application/json"}
API_KEY = os.environ.get("LLAMA_API_KEY")
if API_KEY:
    HEADERS["Authorization"] = f"Bearer {API_KEY}"


# --------------------------------------------------------------------------
# HTTP helper
# --------------------------------------------------------------------------
class HttpError(RuntimeError):
    def __init__(self, code: int, message: str, url: str):
        super().__init__(f"HTTP {code} from {url}: {message}")
        self.code, self.message, self.url = code, message, url


def _error_message(body: str) -> str:
    """Extract a readable message from llama.cpp error bodies, e.g.
    {"code":400,"message":"..."} or {"error":{"message":"..."}}."""
    try:
        d = json.loads(body)
    except json.JSONDecodeError:
        return body.strip()[:500]
    if isinstance(d, dict):
        err = d.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if err:
            return str(err)
        if d.get("message"):
            return str(d["message"])
    return body.strip()[:500]


@contextmanager
def _http_errors(method: str, url: str, timeout: float):
    """Translate urllib errors into readable exceptions."""
    try:
        yield
    except (TimeoutError, socket.timeout):
        raise RuntimeError(f"{method} {url} timed out (no data for {timeout:.0f}s)") from None
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise HttpError(e.code, _error_message(detail), url) from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            raise RuntimeError(f"{method} {url} timed out (no data for {timeout:.0f}s)") from None
        raise RuntimeError(f"{method} {url} failed: {e.reason}") from None


def _http(method: str, url: str, payload=None, timeout=REQUEST_TIMEOUT):
    """Returns parsed JSON (or raw text if the body is not JSON)."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=HEADERS, method=method)
    with _http_errors(method, url, timeout):
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def _chat_stream(payload: dict, timeout: float, deadline=None, log=None, on_progress=None) -> dict:
    """POST /v1/chat/completions with stream=true and assemble the message.

    `timeout` is an idle timeout (max silence between two chunks), not a limit on
    the whole generation. Returns {"content", "reasoning_content", "tool_calls",
    "finish_reason"}.
    """
    log = log or (lambda msg: None)
    body = json.dumps({**payload, "stream": True}).encode("utf-8")
    headers = {**HEADERS, "Accept": "text/event-stream"}
    req = urllib.request.Request(CHAT_ENDPOINT, data=body, headers=headers, method="POST")

    content: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, dict] = {}
    finish = None
    timings = None
    chunks = 0
    t0 = time.time()
    first_at = None
    last_log = t0

    with _http_errors("POST", CHAT_ENDPOINT, timeout):
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            log(f"  request accepted after {time.time() - t0:.1f}s, waiting for tokens")
            for raw in resp:
                now = time.time()
                if deadline is not None and now > deadline:
                    raise RuntimeError("Time limit reached while the model was generating.")
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("error"):
                    raise RuntimeError(f"LLM error: {_error_message(data)}")
                if obj.get("timings"):
                    timings = obj["timings"]
                for ch in obj.get("choices") or []:
                    d = ch.get("delta") or {}
                    if d.get("content"):
                        content.append(d["content"])
                    if d.get("reasoning_content"):
                        reasoning.append(d["reasoning_content"])
                    for tc in d.get("tool_calls") or []:
                        e = calls.setdefault(
                            tc.get("index", 0),
                            {"id": None, "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        if tc.get("id"):
                            e["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name") and not e["function"]["name"]:
                            e["function"]["name"] = fn["name"]
                        if fn.get("arguments"):
                            e["function"]["arguments"] += fn["arguments"]
                    if ch.get("finish_reason"):
                        finish = ch["finish_reason"]
                chunks += 1
                if first_at is None:
                    first_at = now
                    log(f"  first token after {now - t0:.1f}s")
                if now - last_log >= 15:
                    last_log = now
                    log(
                        f"  generating... {chunks} chunks, {sum(map(len, reasoning))} chars thinking, "
                        f"{sum(map(len, content))} chars answer"
                    )
                    if on_progress:
                        on_progress(chunks)

    dur = time.time() - t0
    speed = f", {timings['predicted_per_second']:.1f} tok/s" if timings and timings.get("predicted_per_second") else ""
    log(f"  done: {chunks} chunks in {dur:.1f}s{speed}, finish_reason={finish}")
    return {
        "content": "".join(content),
        "reasoning_content": "".join(reasoning),
        "tool_calls": [calls[i] for i in sorted(calls)],
        "finish_reason": finish,
    }


# --------------------------------------------------------------------------
# /tools  ->  OpenAI "tools" array
# --------------------------------------------------------------------------
def _to_openai_tool(entry) -> dict | None:
    """Normalize one entry of GET /tools to
    {"type": "function", "function": {"name", "description", "parameters"}}.

    Tolerates several shapes, because the /tools format is experimental:
      - already OpenAI:      {"type":"function","function":{...}}
      - wrapped:             {"tool": "x", "definition": {"type":"function","function":{...}}}
      - flat:                {"name","description","parameters"}
      - MCP style:           {"name","description","inputSchema"}
    """
    if not isinstance(entry, dict):
        return None

    node = entry.get("definition") if isinstance(entry.get("definition"), dict) else entry
    fn = node.get("function") if isinstance(node.get("function"), dict) else node

    name = fn.get("name") or entry.get("tool") or entry.get("name")
    if not name:
        return None

    params = (
        fn.get("parameters")
        or fn.get("inputSchema")
        or fn.get("input_schema")
        or {"type": "object", "properties": {}}
    )
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": fn.get("description", ""),
            "parameters": params,
        },
    }


def _load_tools() -> list[dict]:
    raw = _http("GET", TOOLS_ENDPOINT)
    if isinstance(raw, dict):  # e.g. {"tools": [...]} or {"data": [...]}
        raw = raw.get("tools") or raw.get("data") or list(raw.values())
    if not isinstance(raw, list):
        raise RuntimeError(f"Unexpected response from GET /tools: {str(raw)[:300]}")

    tools = []
    for entry in raw:
        tool = _to_openai_tool(entry)
        if not tool:
            continue
        name = tool["function"]["name"]
        if name in EXCLUDE_TOOLS or name.startswith(EXCLUDE_PREFIXES):
            continue
        tools.append(tool)
    return tools


# --------------------------------------------------------------------------
# Tool execution via POST /tools
# --------------------------------------------------------------------------
def _truncate(text: str) -> str:
    if len(text) <= MAX_TOOL_OUTPUT:
        return text
    return text[:MAX_TOOL_OUTPUT] + f"\n...[truncated, {len(text) - MAX_TOOL_OUTPUT} more chars]"


def _call_tool(name: str, arguments, allowed: set[str], timeout: float = REQUEST_TIMEOUT) -> str:
    """Run one tool through llama.cpp. Never raises: errors are returned as text
    so the LLM can see them and react."""
    if name not in allowed:
        return f"Error: unknown tool '{name}'. Available tools: {', '.join(sorted(allowed))}"
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError as e:
            return f"Error: arguments are not valid JSON ({e}): {arguments[:200]}"
    if not isinstance(arguments, dict):
        return f"Error: arguments must be a JSON object, got {type(arguments).__name__}"

    try:
        res = _http("POST", TOOLS_ENDPOINT, {"tool": name, "params": arguments}, timeout)
    except HttpError as e:
        missing = re.search(r"key '([^']+)' not found", e.message)
        if e.code == 400 and missing:
            return f"Error: missing required parameter '{missing.group(1)}'."
        return f"Error: {e.message} (HTTP {e.code})"
    except Exception as e:
        return f"Error: {e}"

    if isinstance(res, dict):
        if "error" in res:
            return _truncate(f"Error: {res['error']}")
        if "plain_text_response" in res:
            return _truncate(str(res["plain_text_response"]))
        return _truncate(json.dumps(res, ensure_ascii=False))
    return _truncate(str(res))


# --------------------------------------------------------------------------
# Job storage
# --------------------------------------------------------------------------
def _job_path(job_id: str) -> Path:
    return JOBS_DIR / f"{job_id}.json"


def _read_job(job_id: str) -> dict:
    return json.loads(_job_path(job_id).read_text())


def _write_job(job_id: str, data: dict) -> None:
    tmp = _job_path(job_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(_job_path(job_id))  # atomic


# --------------------------------------------------------------------------
# The agent loop (shared by ask_qwen and the detached worker)
# --------------------------------------------------------------------------
def _log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def _agent_loop(
    prompt: str,
    state: dict,
    save,
    *,
    log=None,
    system: str,
    max_steps: int,
    max_tokens: int,
    thinking: bool,
    deadline: float | None = None,
) -> str:
    """Chat with the LLM, execute its tool calls via /tools, feed the results back,
    repeat until it answers without a tool call. Returns the final text; raises
    RuntimeError on failure.

    `state` is mutated (tools, messages, step, last_tool) and `save()` is called
    after each change, so a caller can persist progress. `deadline` is an absolute
    time.time() value after which the loop gives up (None = no limit).
    """

    def remaining() -> float:
        if deadline is None:
            return REQUEST_TIMEOUT
        left = deadline - time.time()
        if left <= 0:
            raise RuntimeError(
                f"Time limit reached after {state.get('step', 0)} step(s). "
                "Use start_task for longer jobs."
            )
        return min(REQUEST_TIMEOUT, left)

    log = log or (lambda msg: None)
    log("loading tools from /tools")
    tools = _load_tools()
    allowed = {t["function"]["name"] for t in tools}
    log(f"{len(tools)} tools: {', '.join(sorted(allowed))}")
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    state.update(tools=sorted(allowed), messages=messages, step=0)

    for step in range(1, max_steps + 1):
        payload = {
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": thinking},
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
            "cache_prompt": True,
        }
        if MODEL:
            payload["model"] = MODEL

        log(f"step {step}: calling LLM ({len(messages)} messages)")

        def progress(n):
            state["gen_chunks"] = n
            save()

        msg = _chat_stream(payload, remaining(), deadline, log, progress)
        tool_calls = msg["tool_calls"]

        assistant = {"role": "assistant", "content": msg["content"]}
        if tool_calls:
            for tc in tool_calls:  # make sure every call has an id
                tc["id"] = tc.get("id") or uuid.uuid4().hex[:12]
            assistant["tool_calls"] = tool_calls
        messages.append(assistant)
        state["step"] = step

        if not tool_calls:
            text = msg["content"].strip()
            if msg["finish_reason"] == "length":
                if not text:
                    raise RuntimeError(
                        f"The model hit max_tokens ({max_tokens}) before giving an answer "
                        "(probably still thinking). Raise max_tokens or disable thinking."
                    )
                text += f"\n[truncated: max_tokens ({max_tokens}) reached]"
            if not text:
                text = msg["reasoning_content"].strip()
            if not text:
                raise RuntimeError("The model returned an empty answer.")
            save()
            return text

        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            state["last_tool"] = name
            save()  # progress visible while the tool runs
            log(f"step {step}: tool {name} {str(fn.get('arguments', ''))[:200]}")
            output = _call_tool(name, fn.get("arguments", {}), allowed, remaining())
            log(f"step {step}: tool {name} -> {output[:150]!r}")
            messages.append(
                {"role": "tool", "tool_call_id": tc["id"], "name": name, "content": output}
            )
        save()

    raise RuntimeError(f"Stopped after {max_steps} steps without a final answer.")


def _run_worker(job_id: str) -> None:
    """Entry point of the detached worker process."""
    job = _read_job(job_id)

    def save():
        job["updated"] = time.time()
        _write_job(job_id, job)

    try:
        _log(f"worker {job_id} started (pid {os.getpid()})")
        job.update(status="running", started=time.time())
        save()
        job["result"] = _agent_loop(
            job["prompt"],
            job,
            save,
            log=_log,
            system=job["system"],
            max_steps=job["max_steps"],
            max_tokens=job["max_tokens"],
            thinking=job["thinking"],
        )
        job["status"] = "done"
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)

    job["finished"] = time.time()
    save()
    _log(f"worker {job_id} finished: {job['status']} {job.get('error', '')}")


# --------------------------------------------------------------------------
# MCP tools
# --------------------------------------------------------------------------
@mcp.tool()
def ask_qwen(prompt: str, max_steps: int = ASK_MAX_STEPS, thinking: bool = False) -> str:
    """Send a prompt to the Qwen3.5-9B model and wait for the answer (fast, synchronous).
    The model can call tools (files, shell, ...) in an automated loop before it answers.
    For long-running jobs use start_task instead."""
    try:
        return _agent_loop(
            prompt,
            {},
            lambda: None,
            system=ASK_SYSTEM_PROMPT,
            max_steps=max_steps,
            max_tokens=4096,
            thinking=thinking,
            deadline=time.time() + ASK_TIMEOUT,
        )
    except Exception as e:
        return f"Error: {e}"


@mcp.tool()
def start_task(
    prompt: str,
    max_steps: int = MAX_STEPS,
    thinking: bool = True,
    max_tokens: int = 524288,
) -> str:
    """Start a long-running autonomous AI task in the background and return immediately.
    The task is an automated chat in which the AI may call tools (files, shell, ...)
    until it has a final answer. Poll the result with get_task(job_id)."""
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:8]
    _write_job(
        job_id,
        {
            "status": "queued",
            "created": time.time(),
            "prompt": prompt,
            "system": SYSTEM_PROMPT,
            "max_steps": max_steps,
            "max_tokens": max_tokens,
            "thinking": thinking,
            "step": 0,
        },
    )

    # Double spawn: a tiny launcher starts the worker in its own session and exits
    # immediately, so the worker is orphaned at once and adopted by PID 1 (like the
    # classic double fork). It is then no longer a descendant of this server, and
    # nothing here needs to reap it.
    launcher = (
        "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, sys.argv[1], '--worker', sys.argv[2]],\n"
        "    stdin=subprocess.DEVNULL, stdout=open(sys.argv[3], 'ab'),\n"
        "    stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)\n"
    )
    subprocess.run(
        [sys.executable, "-c", launcher, os.path.abspath(__file__), job_id,
         str(JOBS_DIR / f"{job_id}.log")],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        timeout=15,
    )
    return f"Task started. job_id={job_id}. Query status/result with get_task('{job_id}')."


@mcp.tool()
def get_task(job_id: str) -> str:
    """Get the status and (when finished) the result of a background task."""
    if not _job_path(job_id).exists():
        return f"Unknown job_id: {job_id}"
    job = _read_job(job_id)
    status = job["status"]
    if status == "done":
        return f"Done after {job.get('step', '?')} step(s):\n{job['result']}"
    if status == "error":
        return f"Failed: {job.get('error')}"
    started = job.get("started") or job["created"]
    extra = f", last tool: {job['last_tool']}" if job.get("last_tool") else ""
    idle = f", last activity {int(time.time() - job['updated'])}s ago" if job.get("updated") else ""
    return (
        f"Status: {status} (for {int(time.time() - started)}s, "
        f"step {job.get('step', 0)}/{job['max_steps']}{extra}{idle}). Query again later."
    )


@mcp.tool()
def list_tasks() -> str:
    """List all known background tasks with their status."""
    if not JOBS_DIR.exists():
        return "No tasks."
    lines = []
    for p in sorted(JOBS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime):
        try:
            job = json.loads(p.read_text())
            lines.append(f"{p.stem}: {job['status']} - {job.get('prompt', '')[:60]}")
        except Exception:
            continue
    return "\n".join(lines) or "No tasks."


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        _run_worker(sys.argv[2])
        sys.exit(0)

    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport=transport)
