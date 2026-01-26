
# client.py
# Interactive terminal chat that uses Bedrock (client-side LLM) to plan MCP tool calls.
# It greets you, accepts natural language, routes to MCP tools, and logs a transcript.

import json
import time
import uuid
import queue
import boto3
import subprocess
import threading
import sys

# =========================
# Configuration
# =========================

SERVER_CMD = [
    "py", "-u",
    r"C:\Users\Vasala\Documents\chatbot_shortlist_folder\mcp\server.py"  # <-- ensure this points to your updated server
]

bedrock = boto3.client(
    service_name="bedrock-runtime",
    region_name="us-east-1"
)

BEDROCK_REGION = "us-east-1"
BEDROCK_MODEL_ID = "amazon.nova-pro-v1:0"
DEFAULT_TIMEOUT = 10.0

# Enable/disable LLM; if disabled, very simple regex routing could be used (not included).
USE_BEDROCK = True

# Where to persist the running transcript (under your project, via MCP; see save_transcript())
TRANSCRIPT_PATH = "notes/chat_transcript.txt"

# =========================
# Bedrock helpers (client-side LLM)
# =========================

def call_bedrock(prompt: str) -> str:
    response = bedrock.converse(
        modelId=BEDROCK_MODEL_ID,
        messages=[
            {
                "role": "user",
                "content": [{"text": prompt}]
            }
        ],
        inferenceConfig={
            "maxTokens": 300,
            "temperature": 0.3
        }
    )

    return response["output"]["message"]["content"][0]["text"]


ROUTING_SYSTEM = """You are an AI assistant that decides when to respond naturally and when to call MCP tools.

You ALWAYS output STRICT JSON in this schema:

{
  "type": "chat" | "tool",
  "tool": null | "<tool_name>",
  "arguments": {},
  "response": "<assistant chat text when type='chat'>"
}

Rules:

1. If the user message is conversational (like "hi", "hey", "how are you", "what's up"),
   respond with type="chat" and give a friendly answer. Do NOT call any tool.

2. If the user asks to see folders, paths, or navigate:
   - "show my directory", "where am I", "send cwd" => tool="get_cwd"
   - "list files", "show things here" => tool="list_dir", arguments={"path":"."}
   - "go back", "go up", "one folder up" => tool="go_up", arguments={"levels":1}
   - "change to <folder>" => tool="set_cwd", arguments={"path": "<folder>"}

3. If the user wants to create a file:
   - tool = "create_file_smart"
   - arguments must include { "path": "<filename>", "content": "<full content>", "policy": "rename_increment" }

4. NEVER ask the user for confirmation.
   If file exists, always prefer "rename_increment" policy.

5. ONLY one tool call per turn.

6. When generating code (like Python), fill the entire file body in "content".

7. If the user explicitly says “show me the transcript” or similar, respond with type="chat".

8. NO markdown, NO additional words outside the JSON.

You must ALWAYS produce STRICT JSON according to this schema.
"""

def plan_with_llm(user_text, history_for_llm):
    prompt = ROUTING_SYSTEM.strip() + "\n\n"

    for role, text in history_for_llm[-6:]:
        prompt += f"{role.upper()}: {text}\n"

    prompt += f"\nUSER: {user_text}\nASSISTANT:"

    out = call_bedrock(prompt)

    try:
        return json.loads(out)
    except Exception:
        return {
            "action": "final_answer",
            "tool": None,
            "arguments": {},
            "text": out
        }

proc = subprocess.Popen(
    SERVER_CMD,
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    bufsize=1
)

RESP_BY_ID = {}
RESP_LOCK = threading.Lock()
SERVER_LOGS = queue.Queue()

def _read_stdout():
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        _id = obj.get("id")
        if _id is not None:
            with RESP_LOCK:
                RESP_BY_ID[_id] = obj

def _read_stderr():
    for line in proc.stderr:
        SERVER_LOGS.put(line.rstrip())

threading.Thread(target=_read_stdout, daemon=True).start()
threading.Thread(target=_read_stderr, daemon=True).start()

def send(method: str, params: dict | None = None, id_: str | None = None) -> str:
    if id_ is None:
        id_ = str(uuid.uuid4())
    msg = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        msg["params"] = params
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    return id_

def notify(method: str, params: dict | None = None) -> None:
    msg = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()

def wait_for(id_: str, timeout: float = DEFAULT_TIMEOUT) -> dict | None:
    if id_ is None:
        return None
    end = time.time() + (timeout or 0)
    while time.time() < end:
        with RESP_LOCK:
            if id_ in RESP_BY_ID:
                return RESP_BY_ID.pop(id_)
        time.sleep(0.01)
    return None

def send_and_wait(method: str, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict | None:
    rid = send(method, params)
    return wait_for(rid, timeout)

def print_logs(prefix="server"):
    had_log = False
    while not SERVER_LOGS.empty():
        if not had_log:
            print(f"\n=== {prefix} stderr (logs) ===")
            had_log = True
        print(SERVER_LOGS.get_nowait())

def extract_structured_result(resp: dict | None):
    """Prefer structuredContent; fallback to parsed text; else None."""
    if not resp or "result" not in resp:
        return None
    result = resp["result"]
    sc = result.get("structuredContent")
    if isinstance(sc, dict):
        return sc
    content = result.get("content") or []
    if content and isinstance(content, list):
        txt = content[0].get("text", "")
        if txt:
            try:
                return json.loads(txt)
            except Exception:
                return {"text": txt}
    return None

# =========================
# MCP handshake
# =========================

init_payload = {
    "protocolVersion": "2025-03-26",
    "capabilities": {"roots": {"listChanged": True}, "sampling": {}},
    "clientInfo": {"name": "ChatClient", "version": "1.0"}
}
init_resp = send_and_wait("initialize", init_payload)
if not (init_resp and "result" in init_resp):
    print("Failed to initialize MCP connection.")
    sys.exit(1)
notify("notifications/initialized")

# =========================
# Chat state & helpers
# =========================

chat_history = []          # [(role, text)]
running_transcript = []    # user/assistant lines; saved to file each turn

def save_transcript():
    """Persist transcript to TRANSCRIPT_PATH using MCP create_file (overwrite)."""
    txt = "\n".join(running_transcript) + "\n"
    args = {
        "name": "create_file",
        "arguments": {
            "path": TRANSCRIPT_PATH,
            "content": txt,
            "overwrite": True,
            "make_dirs": True,
            "encoding": "utf-8"
        }
    }
    resp = send_and_wait("tools/call", args)
    # Not printing the response every turn to keep terminal clean

def route_and_execute(user_text: str):
    """Plan with LLM and execute exactly one tool call (if any)."""
    # 1) LLM plan
    plan = {"action": "final_answer", "tool": None, "arguments": {}, "reason": "disabled"}
    if USE_BEDROCK:
        plan = plan_with_llm(user_text, chat_history)
    ptype = plan.get("type")
    tool = plan.get("tool")
    arguments = plan.get("arguments") or {}

    if ptype == "tool" and tool:
        if tool == "create_file_smart":
            arguments.setdefault("policy", "rename_increment")
            arguments.setdefault("make_dirs", True)
            arguments.setdefault("encoding", "utf-8")

        payload = {"name": tool, "arguments": arguments}
        resp = send_and_wait("tools/call", payload)
        structured = extract_structured_result(resp)

        print(f"\n→ Tool: {tool}")
        print(f"→ Args: {json.dumps(arguments, indent=2)}")
        print("→ Result:", json.dumps(structured, indent=2) if structured else resp)

        assistant_line = f"[TOOL:{tool}] {structured if structured else resp}"
        chat_history.append(("assistant", assistant_line))
        running_transcript.append(f"Assistant: {assistant_line}")
        return

    # Otherwise final answer
    final = plan.get("response") or "Okay."
    print(f"\nAssistant: {final}")
    chat_history.append(("assistant", final))
    running_transcript.append(f"Assistant: {final}")

# =========================
# Greeting + Loop
# =========================

greeting = "How can I assist today?"
print(f"Assistant: {greeting}")
chat_history.append(("assistant", greeting))
running_transcript.append(f"Assistant: {greeting}")
save_transcript()

try:
    while True:
        user_text = input("\nYou: ").strip()
        if user_text.lower() in {"exit", "quit"}:
            print("Assistant: Goodbye! 👋")
            running_transcript.append("Assistant: Goodbye! 👋")
            save_transcript()
            break

        # Add to histories first
        chat_history.append(("user", user_text))
        running_transcript.append(f"You: {user_text}")

        # Route + execute
        route_and_execute(user_text)

        # Persist after each turn
        save_transcript()

finally:
    # Drain logs if any
    print_logs()
    try:
        proc.stdin.close()
    except Exception:
        pass
    proc.terminate()
