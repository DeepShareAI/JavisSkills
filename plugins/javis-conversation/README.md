# javis-conversation

When you save a task to Javis from Claude Code or Codex, this plugin writes a readable copy of that session to a file on your machine. It has one hook, which runs after the Javis `save_task` tool and after no other tool.

**It writes a local file and sends nothing.** The plugin has no network code.

## What is in the file

A Markdown file with the session in order:

- Every message from you and every reply from the assistant, in full. Your answers to a question of the assistant are there too.
- Tool calls, tool results and system text. Each one is cut after 2,000 characters, with a marker such as `[cut: 18,400 more characters]`.
- No images, no thinking, no internal records.
- In a very large session the time can run short. Then the last tool calls, tool results and system texts are left out, each with such a marker, and the assistant is told. The messages are still complete.

A later save in the same session replaces the file. After each save the assistant is told where the file is, how long it is, and how much was masked or cut. If something goes wrong, your save is not affected and the assistant is told why.

## Where the file is

The file is `conversation-<client>-<session id>.md` in the plugin's data folder:

| Client | Default folder |
|---|---|
| Claude Code | `~/.claude/plugins/data/javis-conversation-javis-skills/` |
| Codex | `~/.codex/plugins/data/javis-conversation-javis-skills/` |

Set `JAVIS_CONVERSATION_OUT` to use another folder, see [Settings](#settings). In Codex, set it in `settings.json`. The files stay until you delete them.

## Privacy: read this first

- **The file holds your conversation in clear text.** It is not encrypted. Only your user account can read it, but a backup or sync tool may copy it.
- **Values that look like secrets are replaced** with `[removed: looked like a secret]` before anything is written: bearer tokens, the values after `token=`, `SECRET_KEY=`, `--password` and similar names, passwords in addresses, session cookies, common API key formats (such as Anthropic, OpenAI, AWS, GitHub, Slack and Google), JWTs and private key blocks.
- **Masking is a best effort.** It finds known patterns only. A password in a plain sentence, a password that is only ordinary words, or a key in an unusual format stays in the file. Names and other personal details are not masked. Read the file before you share it.

## Install

You need `python3` (3.9 or newer) on macOS or Linux. Windows is not supported. You also need Javis connected, for example with the `javis-skills` plugin.

**Claude Code**

```
/plugin marketplace add DeepShareAI/JavisSkills
/plugin install javis-conversation@javis-skills
```

**Codex**

1. Run `codex plugin marketplace add DeepShareAI/JavisSkills --ref main`.
2. Install **Javis Conversation** from its card.
3. Open `/hooks`, review the hook and trust it once. Codex skips the hook until you do, and asks again when an update changes the hook or its script.

## Settings

All settings are optional. There are two ways to set them:

1. **The file `settings.json`** in the plugin's data folder. It works in both clients. Create the file, and the folder if it is not there yet:

   | Client | Settings file |
   |---|---|
   | Claude Code | `~/.claude/plugins/data/javis-conversation-javis-skills/settings.json` |
   | Codex | `~/.codex/plugins/data/javis-conversation-javis-skills/settings.json` |

   ```json
   {
     "JAVIS_CONVERSATION_OUT": "~/conversations",
     "JAVIS_CONVERSATION_DEBUG": "1"
   }
   ```

2. **Environment variables** with the same names, set where you start the client. In Codex, the variables of your terminal may not reach the hook. Use `settings.json` there.

A variable that is set and not empty comes before the file. Without both, the default is used.

In the file, a value is a text or a number. `true` means `"1"`, and `false` means not set. `JAVIS_CONVERSATION_OUT` must be an absolute path or start with `~`, your home folder. If the file or a part of it cannot be used, the conversation is still written and the assistant is told.

| Setting | Effect |
|---|---|
| `JAVIS_CONVERSATION_OUT=<folder>` | Write to this folder instead of the plugin's data folder. |
| `JAVIS_CONVERSATION_TOOLS=full` | Do not cut tool calls, tool results and system text. |
| `JAVIS_CONVERSATION_DRY_RUN=1` | Write the file and send nothing. This version never sends anything, so it changes nothing today. |
| `JAVIS_CONVERSATION_DEBUG=1` | Also write `hook-input.json` (masked), `timing.txt` and `result.json` to the same folder. `timing.txt` says whether `settings.json` was read and names the variables that reached the hook, without their values. |
| `JAVIS_CONVERSATION_WAIT_SECONDS=<n>` | Longest wait for the session file to hold the save, 0 to 40 seconds. Default: 10. It ends at half of `JAVIS_CONVERSATION_TIME_LIMIT` at the latest, so that there is time to write the file. |
| `JAVIS_CONVERSATION_TIME_LIMIT=<n>` | Longest run after a save, in seconds. Default: 50. The client itself stops the hook after 60. |
| `JAVIS_CONVERSATION_PYTHON=<path>` | Use this Python and no other. If it does not work, no file is written. **Environment variable only:** it is needed before `settings.json` can be read. |

## Convert a session file by hand

```bash
scripts/javis-conversation --file <session file> --out <folder>
```

It reads Claude Code `.jsonl` files and Codex `.jsonl` and `.jsonl.zst` files. It does not read `settings.json`.
