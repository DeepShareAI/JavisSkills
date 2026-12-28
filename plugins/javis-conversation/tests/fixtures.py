"""Invented session files for the tests. No text here comes from a real session.

Everything is built in code, so the repo holds no large files. Values that look like keys are
put together from pieces, so that a secret scanner does not take them for real ones.
"""
import base64
import json
import struct

TIME = "2026-01-02T03:04:%02d.000Z"
SESSION = "11111111-2222-4333-8444-555555555555"
SAVE_TOOL = "mcp__plugin_javis-skills_javis-mcp__save_task"
CALL_ID = "toolu_fixture_save"
CODEX_CALL_ID = "call_fixture_save"
TASK = "fixture demo task"  # the name in the reply
ASKED = "fixture asked name"  # another name in the call: the line must name the task of the reply
SAVE_INPUT = {"name": ASKED, "note": "invented note"}
SAVE_REPLY = {"save_number": 7, "task": {"name": TASK, "slug": "fixture-demo-task", "status": "open"}}
TICKET = "FIXTURETICKET4f9a8b7c6d5e4f3a2b1c"
UPLOAD_TICKET = "UPLOADPROOF-TICKET-" + "x7Kq_2mZ9-wLr4Tn8Vb"
MARK = "[removed: looked like a secret]"


def filled(start, end, size):
    """start + invented words + end, exactly size characters."""
    words = "lorem ipsum dolor sit amet "
    room = size - len(start) - len(end)
    return start + (words * (room // len(words) + 1))[:room] + end


USERS = [
    "FIXTURE-USER-1 Please write the demo file.",
    filled("FIXTURE-USER-2 ", " FIXTURE-LONG-WORDS-END", 30000),
    "FIXTURE-USER-3 Now save where we are.\n\n  indented line, *stars*, café 你好 😀\n",
]
ASSISTANTS = [
    "FIXTURE-ASSISTANT-1 I will write it.",
    filled("FIXTURE-ASSISTANT-2 I have read the long message. ", " FIXTURE-LONG-REPLY-END", 3000),
    "FIXTURE-ASSISTANT-3 Saving to Javis now.",
]
SYSTEM_TEXT = filled("FIXTURE-SYSTEM ", " end of the injected text", 5000)
TOOL_RESULT = filled("wrote the file ", " FIXTURE-TOOL-RESULT-END", 63000)
_EMPTY = json.dumps({"file_path": "/work/demo.txt", "content": ""})
TOOL_INPUT = {"file_path": "/work/demo.txt",
              "content": filled("", "FIXTURE-TOOL-INPUT-END", 20400 - len(_EMPTY))}


def reply_with_ticket(ticket=TICKET, have=()):
    reply = dict(SAVE_REPLY)
    reply["conversation_upload"] = {"ticket": ticket, "expires_at": "2026-01-02T04:00:00Z", "have": list(have)}
    return reply


def has_surrogate(text):
    return any(0xD800 <= ord(c) <= 0xDFFF for c in text)


class Claude:
    """Builds the lines of a Claude Code session file."""

    def __init__(self, session=SESSION):
        self.session = session
        self.records = []

    def add(self, record_type, **fields):
        number = len(self.records) + 1
        record = {"type": record_type, "uuid": "u%d" % number, "timestamp": TIME % (number % 60),
                  "sessionId": self.session, "isSidechain": False, "version": "2.1.358"}
        record.update(fields)
        self.records.append(record)
        return record

    def user(self, content, **fields):
        fields.setdefault("origin", {"kind": "human"})
        return self.add("user", message={"role": "user", "content": content}, **fields)

    def injected(self, content, **fields):
        return self.add("user", message={"role": "user", "content": content}, **fields)

    def assistant(self, block, **fields):
        if isinstance(block, str):
            block = {"type": "text", "text": block}
        return self.add("assistant", message={"id": "msg_1", "role": "assistant", "content": [block]}, **fields)

    def call(self, call_id, name, tool_input, **fields):
        return self.assistant({"type": "tool_use", "id": call_id, "name": name, "input": tool_input}, **fields)

    def result(self, call_id, content, **fields):
        return self.injected([{"type": "tool_result", "tool_use_id": call_id, "content": content}], **fields)

    def save(self, reply=None, call_id=CALL_ID, answered=True):
        self.call(call_id, SAVE_TOOL, SAVE_INPUT)
        if answered:
            text = json.dumps(reply or SAVE_REPLY)
            self.result(call_id, text, toolUseResult=text)


def image():
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "FIXTURE-IMAGE-DATA"}}


def claude_session(reply=None, save=True, answered=True):
    s = Claude()
    s.add("mode", mode="FIXTURE-INTERNAL")
    s.user(USERS[0])
    s.injected(SYSTEM_TEXT, isMeta=True)
    s.assistant({"type": "thinking", "thinking": "FIXTURE-THINKING", "signature": "x"})
    s.assistant(ASSISTANTS[0])
    s.add("call-started", name="Write", input={"content": "FIXTURE-INTERNAL"}, toolUseId="toolu_1")
    s.call("toolu_1", "Write", TOOL_INPUT)
    s.result("toolu_1", [{"type": "text", "text": TOOL_RESULT}, image()], toolUseResult="FIXTURE-INTERNAL")
    s.add("queue-operation", operation="enqueue", content="FIXTURE-INTERNAL")
    s.user(USERS[1])
    s.assistant(ASSISTANTS[1])
    s.user([{"type": "text", "text": USERS[2]}, image()], promptSource="queued")
    s.add("api-request-blob", message={"role": "user", "content": "FIXTURE-INTERNAL"})
    s.injected("FIXTURE-INTERNAL words of a subagent", isSidechain=True)
    s.assistant(ASSISTANTS[2])
    if save:
        s.save(reply, answered=answered)
    s.add("last-prompt", lastPrompt="FIXTURE-INTERNAL")
    return s.records


class Codex:
    """Builds the lines of a Codex rollout."""

    def __init__(self, mode="legacy", session=SESSION):
        self.records = []
        self.line("session_meta", {"id": session, "timestamp": TIME % 0, "cwd": "/work", "originator": "codex",
                                   "cli_version": "0.0.0", "history_mode": mode,
                                   "base_instructions": {"text": "FIXTURE-INTERNAL"}})

    def line(self, record_type, payload):
        self.records.append({"timestamp": TIME % (len(self.records) % 60), "type": record_type, "payload": payload})

    def item(self, item_type, **fields):
        self.line("response_item", dict(fields, type=item_type))

    def event(self, event_type, **fields):
        self.line("event_msg", dict(fields, type=event_type))

    def message(self, role, *texts, **fields):
        kind = "output_text" if role == "assistant" else "input_text"
        content = [t if isinstance(t, dict) else {"type": kind, "text": t} for t in texts]
        self.item("message", role=role, content=content, **fields)

    def save(self, reply=None):
        self.item("function_call", name="save_task", namespace="mcp__plugin_javis-skills_javis-mcp",
                  arguments=json.dumps(SAVE_INPUT), call_id=CODEX_CALL_ID)
        result = {"content": [{"type": "text", "text": json.dumps(reply or SAVE_REPLY)}]}
        self.event("mcp_tool_call_end", call_id=CODEX_CALL_ID, result={"Ok": result},
                   invocation={"server": "plugin_javis-skills_javis-mcp", "tool": "save_task", "arguments": SAVE_INPUT})
        self.item("function_call_output", call_id=CODEX_CALL_ID,
                  output="Wall time: 1 seconds\nOutput:\n" + json.dumps(reply or SAVE_REPLY))


def codex_session(reply=None):
    s = Codex()
    s.line("turn_context", {"cwd": "/work", "summary": "FIXTURE-INTERNAL"})
    s.message("user", USERS[0])
    s.event("user_message", message=USERS[0])
    s.message("developer", SYSTEM_TEXT)
    s.item("reasoning", summary=[{"type": "summary_text", "text": "FIXTURE-THINKING"}],
           encrypted_content="FIXTURE-THINKING")
    s.event("agent_reasoning", text="FIXTURE-THINKING")
    s.message("assistant", ASSISTANTS[0], phase="commentary")
    s.event("agent_message", message=ASSISTANTS[0])
    s.item("function_call", name="write_file", arguments=json.dumps(TOOL_INPUT), call_id="call_1")
    s.item("function_call_output", call_id="call_1", output=[
        {"type": "input_text", "text": TOOL_RESULT},
        {"type": "input_image", "image_url": "data:image/png;base64,FIXTURE-IMAGE-DATA"}])
    s.message("user", USERS[1])
    s.event("user_message", message=USERS[1])
    s.message("assistant", ASSISTANTS[1], phase="final_answer")
    s.event("agent_message", message=ASSISTANTS[1])
    s.message("user", USERS[2], "<image name=[Image #1]>",
              {"type": "input_image", "image_url": "data:image/png;base64,FIXTURE-IMAGE-DATA"}, "</image>")
    s.event("user_message", message=USERS[2])
    s.line("world_state", {"text": "FIXTURE-INTERNAL"})
    s.message("assistant", ASSISTANTS[2])
    s.event("agent_message", message=ASSISTANTS[2])
    s.save(reply)
    return s.records


KEY_BEGIN = "-----BEGIN RSA " + "PRIVATE KEY-----"
KEY_END = "-----END RSA " + "PRIVATE KEY-----"
KEY_BLOCK = "\n".join([KEY_BEGIN, "FIXTUREPRIVATEKEY0123456789abcdefABCDEF+/0123456789abcdefABCDEF==",
                       "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5", KEY_END])
BEARER = "Bearer FIXTUREBEARER0123456789abcdef"
TOKEN = "token=FIXTURETOKEN0123456789"
SK = "sk-" + "FIXTURE0123456789abcdefghij"
JSON_TOKEN = '{"token":"FIXTUREJSONTOKEN0123456789"}'


def secrets_session():
    s = Claude()
    s.user("Use %s and %s please." % (BEARER, TOKEN))
    s.injected("<system-reminder>key %s</system-reminder>" % SK, isMeta=True)
    s.assistant("The key is %s and the block is\n%s\ndone." % (SK, KEY_BLOCK))
    s.call("toolu_1", "Bash", {"command": "curl -H 'Authorization: %s'" % BEARER, "body": JSON_TOKEN, "pem": KEY_BLOCK})
    s.result("toolu_1", JSON_TOKEN + "\n" + KEY_BLOCK)
    s.save(reply_with_ticket())
    s.assistant("The ticket was %s, I will not use it." % TICKET)
    return s.records


def jsonl(records):
    return ("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n").encode("utf-8")


def zstd_frame(data):
    """A valid zstd frame made of stored blocks, so that the tests need no zstd program."""
    out = [b"\x28\xb5\x2f\xfd\xa0", struct.pack("<I", len(data))]
    size = 128 * 1024
    blocks = [data[i:i + size] for i in range(0, len(data), size)] or [b""]
    for number, block in enumerate(blocks):
        header = (len(block) << 3) | (number == len(blocks) - 1)
        out += [struct.pack("<I", header)[:3], block]
    return b"".join(out)


# The same kind of file as a program writes it: a compressed block, a window size and a checksum.
# Made from an invented Codex session with `zstd -19 --check`.
PACKED = base64.b64decode(
    "KLUv/QRoZQoAFhA1IiBt3WDZ6QwNEUkkFt2IrU5FXSS43AjM3rDKKNciChAihIopAC4ALQAbpWrlPj8HxnZnZ1l9Y4mmoKoKVWZR"
    "RtEmUYeoG0g0aYxp8u07v/5mBb4N1bMRS8+pvB0UOhnCaSmCofjM+As76hkfM1IB1CPglmUhcIqiLC5xSOtmQQE/SdjWAuSHcbJP"
    "UpyPH0bpPBGA67raQUHDsWgaDLdwIDQJDIOP4Pd/pvkO2+EOzUix95UUCPZGyyZTDven+HDf232TxtG682O43nl6YBA/npUs4QQv"
    "IEACQhwjdrhZWmdmatxnyt/ZaW5m1iiHC4DEOxy7WG7O21aE4wPfZ2mU4g1aKVQ8yDQSjSAhDJvF0T4oN981G7ZYlKRwaeG3UbwA"
    "sAHDCcYFoAD3CCGiqJ5WDc1Nb94if4jeFsBIDmBKYtEaLph9pJ9AlAFVVLG7")
PACKED_TEXTS = ["packed question", "packed answer " + "again and again " * 40, "last packed words"]
