# javis-conversation

When you save a task to Javis from Claude Code or Codex, this plugin keeps the conversation of that session with the task. It has one hook, which runs after a tool with the name `save_task`. It writes nothing, sends nothing and shows you nothing unless the reply is that of a Javis save, and it only uploads when the server has `javis` in its name.

- **When Javis offers an upload** in its reply to that save, the plugin uploads what is new in the session to that task. No local file is written.
- **Without an offer**, or with `JAVIS_CONVERSATION_DRY_RUN=1`, it writes a readable copy of the whole session to a file on your machine and sends nothing.

After each Javis save, Claude Code or Codex shows you one line, and the assistant gets the same line: how much was uploaded or written, and how much was masked or cut. If something goes wrong, your save is not affected and the line says why. After a `save_task` of another server, or a reply of Javis that is no save, you are shown nothing. Only the assistant is told that nothing was written and nothing was sent.

## What is uploaded, and how to stop it

**What.** The readable text described in [What is in the text](#what-is-in-the-text): your messages and the replies of the assistant in full, and tool calls, tool results and system text, each cut after 2,000 characters. If you set `JAVIS_CONVERSATION_TOOLS=full`, they are uploaded in full. So that Javis can tell the headings of the text from your words, each uploaded part starts with the line `<!-- javis-conversation format 2 -->`, and a line of a message or tool text that begins with `#` is sent with a `\` in front of it (also where a very long line is cut between two parts in front of a `#`). The local file does not have these two changes. Words that you type when you refuse a tool call stand under your name in an upload only when the client has recorded the refusal; otherwise they are uploaded as part of the tool result. With the text go the session id, the name and version of the client, the id of the last record sent, the number of masked values and a checksum. The first upload holds the session from its start, also what was said before the save. A later save to the same task in the same session uploads only what is new. A save to another task stores the whole session with that task too. A forked session counts as a session of its own and is stored whole, with the words it shares with the first one.

**When.** Only when you or the assistant save a task to Javis, and only when Javis offers an upload in the reply to that save. Nothing is uploaded at any other time. In Claude Code, Javis offers uploads when it is connected through the `javis-skills` plugin or directly. With the claude.ai connector there is no offer, and the plugin writes the local file. The name under which Javis is connected must contain `javis`. A save through a server with another name is only written to the local file, because another server could offer an upload to a task that is not yours.

**Where to.** To Javis, at the one address `https://javis.is`, over an encrypted connection. The address is fixed in the script. No setting and no reply can change it. The upload uses a ticket from the save reply that opens only this one task for a few minutes. The plugin does not use a proxy and does not follow redirects, so **a machine that reaches the internet only through a proxy cannot upload**. You and the assistant are told that Javis could not be reached. If a firewall drops the connection, each save waits up to 5 seconds for it. Set `JAVIS_CONVERSATION_DRY_RUN` to `1` on such a machine: then there is no wait, and you get the local file.

**What is masked.** Values that look like secrets are replaced before anything is uploaded. This is a best effort and not a guarantee, see [Privacy](#privacy-read-this-first).

**How to stop it.** Any one of these:

| To stop | Do this |
|---|---|
| every upload from this machine | Set `JAVIS_CONVERSATION_DRY_RUN` to `1`, as an environment variable or in `settings.json` (see [Settings](#settings)). The plugin then writes the local file only. |
| the upload of one save | Ask the assistant to save with `keep_conversation` set to false. Javis then offers no upload, and the plugin writes the local file. **This only delays the upload:** the next save to that task that offers an upload also sends what was said before it. To keep a session off Javis, use `JAVIS_CONVERSATION_DRY_RUN=1`, or `keep_conversation` false for every later save of that session. |
| the plugin | Uninstall `javis-conversation`. |

**How long it is kept.** Javis deletes the conversation of a chat 90 days after the last upload of that chat.

**How to remove it.** Ask the assistant to save the task with `conversation_remove` set to true. Javis then deletes all conversation parts of that task, those of other sessions too. That save uploads nothing, unless it also sets `keep_conversation` to true. If the session was saved to several tasks, do this for each task. **A later normal save in the same session uploads the whole session again,** with the words you removed. To prevent that, set `JAVIS_CONVERSATION_DRY_RUN=1`, or save with `keep_conversation` false for the rest of that session.

**When an upload fails** or the time runs short, you and the assistant are told whether nothing or only a part was uploaded, and no local file is written. The next save in the session goes on after the last part that Javis has. If a very long message was sent only in part, it is sent again whole, so its start can be there twice.

- **"The end of the earlier upload was not found"**: the client has removed the record where the last upload ended. The plugin then uploads no part, because it cannot tell what is new, and later saves of that session to that task end in the same way. To go on, ask the assistant for one save with `conversation_remove` true and `keep_conversation` true. This deletes all conversation of that task, also that of other sessions, and uploads this session again from its start.
- **"The secure connection to Javis could not be verified"**: the Python in use may have no root certificates. This is so for the Python from python.org on macOS until you run its `Install Certificates.command`. The plugin then uses the certificates of macOS, if it finds them. If the message stays, run that command, or set `JAVIS_CONVERSATION_PYTHON=/usr/bin/python3`.
- An upload never takes longer than `JAVIS_CONVERSATION_TIME_LIMIT` (50 seconds).

## What is in the text

The session in order, as Markdown:

- Every message from you and every reply from the assistant, in full. Your answers to a question of the assistant are there too.
- Tool calls, tool results and system text. Each one is cut after 2,000 characters, with a marker such as `[cut: 18,400 more characters]`. What an IDE puts in, such as the name of the open file or the selected lines, is system text.
- No images, no thinking, no internal records.
- In a very large session the time can run short. Then the last tool calls, tool results and system texts are left out, each with such a marker, and you and the assistant are told. The messages are still complete.

## Where the local file is

When the plugin writes a file, it is `conversation-<client>-<session id>.md` in the plugin's data folder. A later copy of the same session replaces it.

| Client | Default folder |
|---|---|
| Claude Code | `~/.claude/plugins/data/javis-conversation-javis-skills/` |
| Codex | `~/.codex/plugins/data/javis-conversation-javis-skills/` |

Set `JAVIS_CONVERSATION_OUT` to use another folder, see [Settings](#settings). In Codex, set it in `settings.json`. The files stay until you delete them.

## Privacy: read this first

- **The upload and the file hold your conversation in clear text.** Javis stores what is uploaded with your task. The local file is not encrypted. Only your user account can read it, but a backup or sync tool may copy it.
- **Values that look like secrets are replaced** with `[removed: looked like a secret]` before anything is uploaded or written: bearer tokens, the values after `token=`, `SECRET_KEY=`, `--password` and similar names, passwords in addresses, session cookies, logins in `.netrc`, `.npmrc` and Docker files, common API key formats (such as Anthropic, OpenAI, AWS, GitHub, Slack and Google), JWTs and private key blocks. This also works after common Chinese, Japanese and Korean names for a password or a key.
- **Masking is a best effort.** It finds known patterns only. A password in a plain sentence, a password that is only ordinary words, or a key in an unusual format stays in the text. So can parts of a private key that is mixed with other text or has lost its first line, a secret in the form of a file path, and a secret with a dot in it right before a bracket. Names and other personal details are not masked. To see what would be uploaded, set `JAVIS_CONVERSATION_DRY_RUN=1`, save, and read the file.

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

In the file, a value is a text or a number. `true` means `"1"`, and `false` means not set. `JAVIS_CONVERSATION_OUT` must be an absolute path or start with `~`, your home folder. If the file or a part of it cannot be used, the rest still works and you and the assistant are told. If the whole file cannot be used, or `JAVIS_CONVERSATION_DRY_RUN` in it has an unknown value, it is not clear whether you want uploads. Then nothing is uploaded and the local file is written. The same is true when the file has another name that looks like the dry run, such as `DRY_RUN`.

| Setting | Effect |
|---|---|
| `JAVIS_CONVERSATION_OUT=<folder>` | Write the file to this folder instead of the plugin's data folder. |
| `JAVIS_CONVERSATION_TOOLS=full` | Do not cut tool calls, tool results and system text. **This is also true for uploads:** whole files and command outputs then go to Javis. |
| `JAVIS_CONVERSATION_DRY_RUN=1` | Never upload. Write the whole session to the file and send nothing, also when Javis offers an upload. |
| `JAVIS_CONVERSATION_DEBUG=1` | Also write `hook-input.json` (masked), `timing.txt` and `result.json` to the same folder. `timing.txt` says whether `settings.json` was read and names the variables that reached the hook, without their values. |
| `JAVIS_CONVERSATION_WAIT_SECONDS=<n>` | Longest wait for the session file to hold the save, 0 to 40 seconds. Default: 10. It ends at half of `JAVIS_CONVERSATION_TIME_LIMIT` at the latest, so that there is time to upload or to write the file. |
| `JAVIS_CONVERSATION_TIME_LIMIT=<n>` | Longest run after a save, in seconds, the upload included. Default: 50. The client itself stops the hook after 60. |
| `JAVIS_CONVERSATION_PYTHON=<path>` | Use this Python and no other. If it does not work, nothing is uploaded or written. **Environment variable only:** it is needed before `settings.json` can be read. |

## Convert a session file by hand

```bash
scripts/javis-conversation --file <session file> --out <folder>
```

It reads Claude Code `.jsonl` files and Codex `.jsonl` and `.jsonl.zst` files. It does not read `settings.json`, and it sends nothing.
