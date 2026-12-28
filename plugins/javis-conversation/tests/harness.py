"""Runs the real launcher as a subprocess and keeps what it left. Used by run_case.py and edge_cases.py."""
import glob
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

import fixtures as fx

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PLUGINS = os.path.dirname(PLUGIN)
LAUNCHER = os.path.join(PLUGIN, "scripts", "javis-conversation")
SCRIPT = os.path.join(PLUGIN, "scripts", "javis_conversation.py")
DRIVER = os.path.join(HERE, "upload_driver.py")
DRY = {"JAVIS_CONVERSATION_DRY_RUN": "1"}
# TC-S2-4, R22: every key that the output of a PostToolUse hook may have in Codex 0.180.0. Its schema allows no other
# key, so a reply with one more is refused as a whole and neither the user nor the assistant gets the line.
CODEX_REPLY_KEYS = {"continue", "decision", "hookSpecificOutput", "reason", "stopReason", "suppressOutput", "systemMessage"}
CODEX_INNER_KEYS = {"hookEventName", "additionalContext", "updatedMCPToolOutput"}
NOT_A_SAVE = ": this is not a Javis save ("


class Failed(Exception):
    pass


def check(condition, why):
    if not condition:
        raise Failed(why)


def equal(got, wanted, what):
    if got != wanted:
        raise Failed("%s: got %.300r, wanted %.300r" % (what, got, wanted))


def out_root():
    root = os.environ.get("JV_OUT")
    if not root:
        root = tempfile.mkdtemp(prefix="javis-conversation-tests-")
        os.environ["JV_OUT"] = root
        print("output: " + root)
    return os.path.abspath(root)


def fresh(*parts):
    folder = os.path.join(out_root(), *parts)
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    os.makedirs(folder)
    return folder


def write(folder, name, data):
    path = os.path.join(folder, name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def session(folder, records, name="session.jsonl"):
    return write(folder, name, fx.jsonl(records))


def hook_input(path, response=None, call_id=fx.CALL_ID, **fields):
    data = {"session_id": fx.SESSION, "transcript_path": path, "cwd": "/work", "permission_mode": "default",
            "hook_event_name": "PostToolUse", "tool_name": fx.SAVE_TOOL, "tool_input": fx.SAVE_INPUT,
            "tool_response": json.dumps(fx.SAVE_REPLY) if response is None else response, "tool_use_id": call_id}
    data.update(fields)
    return data


def environment(folder, extra=None):
    """A clean environment: none of the caller's own Javis or plugin settings reach the script."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("JAVIS_", "CLAUDE", "PLUGIN_", "PYTHON")) and k != "JV_OUT"}
    env.update({"JAVIS_CONVERSATION_OUT": folder, "JAVIS_CONVERSATION_DEBUG": "1"})
    for key, value in (extra or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


class Run:
    """What one run of the launcher left."""

    def __init__(self, folder, code, out, err):
        self.folder, self.code, self.out, self.err = folder, code, out, err
        write(folder, "hook-reply.json", out)
        write(folder, "exit.txt", b"%d\n" % code)
        self.files = sorted(glob.glob(os.path.join(folder, "conversation-*.md")))
        self.text = None
        if len(self.files) == 1:
            with open(self.files[0], encoding="utf-8", newline="") as f:
                self.text = f.read()
            shutil.copyfile(self.files[0], os.path.join(folder, "conversation.md"))

    @property
    def line(self):
        """The text for the assistant and the user, after a check of the exact shape that both clients accept."""
        equal(self.code, 0, "exit code")
        equal(self.err, b"", "stderr")
        check(self.out.endswith(b"\n") and self.out.count(b"\n") == 1, "stdout is not exactly one line")
        reply = json.loads(self.out)
        # TC-S2-4, R22: additionalContext reaches only the assistant, systemMessage is what the client shows the user.
        # The user is shown the line of a Javis save, and of a fault. A reply that is not a Javis save (the save_task of
        # another server, a refused save) is not theirs to read: that line goes to the assistant alone, as before.
        quiet = NOT_A_SAVE in reply["hookSpecificOutput"]["additionalContext"]
        equal(list(reply), ["hookSpecificOutput"] if quiet else ["hookSpecificOutput", "systemMessage"], "keys of the reply")
        check(set(reply) <= CODEX_REPLY_KEYS, "a key of the reply that Codex does not accept")
        inner = reply["hookSpecificOutput"]
        equal(sorted(inner), ["additionalContext", "hookEventName"], "keys of hookSpecificOutput")
        check(set(inner) <= CODEX_INNER_KEYS, "a key of hookSpecificOutput that Codex does not accept")
        equal(inner["hookEventName"], "PostToolUse", "hookEventName")
        text = inner["additionalContext"]
        if not quiet:
            equal(reply["systemMessage"], text, "the line for the user and the line for the assistant")
        check(isinstance(text, str) and text and "\n" not in text and '"' not in text, "bad text in the line")
        check("Traceback" not in text, "a traceback is in the line")
        return text

    def debug(self, name):
        with open(os.path.join(self.folder, name), encoding="utf-8") as f:
            return json.load(f) if name.endswith(".json") else f.read()

    def wrote(self):
        line = self.line
        equal(len(self.files), 1, "number of conversation files (line: %s)" % line)
        check(self.files[0] in line, "the line does not give the path: " + line)
        check("othing was sent" in line, "the line does not say that nothing was sent: " + line)
        counts = self.debug("result.json")["counts"]
        equal(counts["masked"], self.text.count(fx.MARK), "counts.masked")
        equal(counts["characters"], len(self.text), "counts.characters")
        for number in (counts["masked"], counts["cut"], counts["characters"]):
            check(format(number, ",") in line, "the line does not give the count %d: %s" % (number, line))
        return self

    def wrote_nothing(self, *words):
        line = self.line
        left = [n for n in os.listdir(self.folder) if "conversation" in n or n.startswith(".javis-copy-")]
        equal(left, [], "conversation files and partial files")
        for word in words:
            check(word in line, "the line does not say %r: %s" % (word, line))
        return self

    def headings(self):
        return [l for l in self.text.split("\n") if l.startswith(("## ", "### "))]


def folder_of(*parts):
    """A new folder below the folder of a test."""
    folder = os.path.join(*parts)
    os.makedirs(folder)
    return folder


def launch(folder, extra=None, args=(), launcher=LAUNCHER):
    return subprocess.Popen([launcher] + list(args), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=environment(folder, extra), cwd=folder)


def finish(folder, process, data):
    if not isinstance(data, bytes):
        data = json.dumps(data).encode("utf-8")
    try:
        out, err = process.communicate(data, timeout=90)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise Failed("the script did not end in 90 s")
    return Run(folder, process.returncode, out, err)


def run(folder, data=b"", extra=None, args=()):
    """The shipped launcher. It would really upload to Javis, so an input with a ticket is only taken with a dry run."""
    text = data if isinstance(data, bytes) else json.dumps(data).encode()
    if b"conversation_upload" in text and (extra or {}).get("JAVIS_CONVERSATION_DRY_RUN") != "1":
        raise Failed("a test with a ticket must be a dry run or use upload()")
    return finish(folder, launch(folder, extra, args), data)


def start_upload(folder, address, extra=None, args=()):
    return launch(folder, extra, ["-I", DRIVER, SCRIPT, address] + list(args), launcher=sys.executable)


def upload(folder, address, data, extra=None, args=()):
    """The shipped script, but with a test listener at the address in place of Javis."""
    return finish(folder, start_upload(folder, address, extra, args), data)


def convert(folder, records, extra=None):
    """The --file mode on invented records."""
    source = session(folder, records)
    return run(folder, args=["--file", source, "--out", folder], extra=extra)


def load_script():
    """The script as a module, for the functions that are tested on their own."""
    spec = importlib.util.spec_from_file_location("javis_conversation", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
