#!/usr/bin/env node
/**
 * Tests of check-manifests.mjs (R1).
 *
 * Copies the tree the validator reads into a temporary folder, checks that the
 * copy passes, then breaks one thing at a time. Each break must make exactly the
 * expected checks fail, with the expected reason. Node builtins only:
 *
 *     node scripts/test-check-manifests.mjs
 *
 * Prints every failed case and one summary line; exits 1 when any case failed.
 */

import { spawnSync } from 'node:child_process';
import { chmodSync, cpSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const NEEDED = ['.claude-plugin', '.agents', 'plugins', 'scripts', 'README.md'];
const SKIPPED = new Set(['__pycache__', '.pytest_cache', '.venv', 'venv', 'node_modules', 'out']);

const CLAUDE_MARKET = '.claude-plugin/marketplace.json';
const CODEX_MARKET = '.agents/plugins/marketplace.json';
const SKILLS = 'plugins/javis-skills';
const CONV = 'plugins/javis-conversation';
const CLAUDE = '.claude-plugin/plugin.json';
const CODEX = '.codex-plugin/plugin.json';
const HOOKS = `${CONV}/hooks/hooks.json`;
const SCRIPT = `${CONV}/scripts/javis-conversation`;

/** Edits for one copy of the tree; every path is relative to its root. */
function editor(root) {
  const at = (p) => join(root, p);
  const t = {
    remove: (p) => rmSync(at(p), { recursive: true }), // throws when it is not there
    write(p, text) {
      mkdirSync(dirname(at(p)), { recursive: true });
      writeFileSync(at(p), text);
    },
    replace(p, from, to) {
      const text = readFileSync(at(p), 'utf8');
      if (!text.includes(from)) throw new Error(`${p} does not hold ${JSON.stringify(from)}`);
      writeFileSync(at(p), text.replaceAll(from, () => to));
    },
    json(p, change) {
      const doc = JSON.parse(readFileSync(at(p), 'utf8'));
      change(doc);
      writeFileSync(at(p), JSON.stringify(doc, null, 2));
    },
    chmod: (p, mode) => chmodSync(at(p), mode),
    rename: (from, to) => renameSync(at(from), at(to)),
    symlink: (target, p) => symlinkSync(target, at(p)),
    entry: (p, name, change) => t.json(p, (d) => change(d.plugins.find((e) => e.name === name))),
    unlist: (p, name) => t.json(p, (d) => { d.plugins = d.plugins.filter((e) => e.name !== name); }),
    command: (value) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].hooks[0].command = value; }),
  };
  return t;
}

/** [what is broken, the checks that must fail, a pattern the output must hold, the break] */
const BROKEN = [
  // names and versions agree per plugin
  ['javis-skills: Claude entry version', [2], /plugin versions disagree/, (t) => t.entry(CLAUDE_MARKET, 'javis-skills', (e) => { e.version = '9.9.9'; })],
  ['javis-skills: Claude manifest version', [2], /plugin versions disagree/, (t) => t.json(`${SKILLS}/${CLAUDE}`, (d) => { d.version = '9.9.9'; })],
  ['javis-skills: Codex manifest version', [2], /plugin versions disagree/, (t) => t.json(`${SKILLS}/${CODEX}`, (d) => { d.version = '9.9.9'; })],
  ['javis-skills: Codex entry version', [2], /plugin versions disagree/, (t) => t.entry(CODEX_MARKET, 'javis-skills', (e) => { e.version = '9.9.9'; })],
  ['javis-skills: Claude manifest name', [2, 3], /plugin names disagree/, (t) => t.json(`${SKILLS}/${CLAUDE}`, (d) => { d.name = 'other'; })],
  ['javis-skills: Codex manifest name', [2, 3], /plugin names disagree/, (t) => t.json(`${SKILLS}/${CODEX}`, (d) => { d.name = 'other'; })],
  ['javis-skills: no version in the Codex manifest', [2], /missing a top-level non-empty string "version"/, (t) => t.json(`${SKILLS}/${CODEX}`, (d) => { delete d.version; })],
  ['Claude marketplace name', [2], /plugin names disagree/, (t) => t.json(CLAUDE_MARKET, (d) => { d.name = 'other'; })],
  ['Codex marketplace name', [2], /plugin names disagree/, (t) => t.json(CODEX_MARKET, (d) => { d.name = 'other'; })],
  ['javis-conversation: Claude entry version', [2], /plugin versions disagree/, (t) => t.entry(CLAUDE_MARKET, 'javis-conversation', (e) => { e.version = '9.9.9'; })],
  ['javis-conversation: Claude manifest version', [2], /plugin versions disagree/, (t) => t.json(`${CONV}/${CLAUDE}`, (d) => { d.version = '9.9.9'; })],
  ['javis-conversation: Codex manifest version', [2], /plugin versions disagree/, (t) => t.json(`${CONV}/${CODEX}`, (d) => { d.version = '9.9.9'; })],
  ['javis-conversation: Codex entry version', [2], /plugin versions disagree/, (t) => t.entry(CODEX_MARKET, 'javis-conversation', (e) => { e.version = '9.9.9'; })],
  ['javis-conversation: Codex entry name', [2, 3], /plugin names disagree/, (t) => t.entry(CODEX_MARKET, 'javis-conversation', (e) => { e.name = 'other'; })],
  ['javis-conversation: Codex manifest name', [2, 3], /plugin names disagree/, (t) => t.json(`${CONV}/${CODEX}`, (d) => { d.name = 'other'; })],

  // both marketplaces list both plugins
  ['javis-conversation not in the Codex marketplace', [3], /does not list plugins\/javis-conversation — Codex/, (t) => t.unlist(CODEX_MARKET, 'javis-conversation')],
  ['javis-conversation not in the Claude marketplace', [3], /does not list plugins\/javis-conversation — Claude/, (t) => t.unlist(CLAUDE_MARKET, 'javis-conversation')],
  ['javis-skills in neither marketplace', [2], /no marketplace lists the plugin "javis-skills"/, (t) => { t.unlist(CLAUDE_MARKET, 'javis-skills'); t.unlist(CODEX_MARKET, 'javis-skills'); }],
  ['a plugin listed twice', [3], /already listed by an earlier entry/, (t) => t.json(CODEX_MARKET, (d) => { d.plugins.push(d.plugins[1]); })],
  ['an entry pointing at a missing folder', [3], /is not a directory \(missing\)/, (t) => t.entry(CODEX_MARKET, 'javis-conversation', (e) => { e.source.path = './plugins/gone'; })],
  ['no Codex manifest', [1, 2, 3, 6, 7, 8], /javis-conversation\/\.codex-plugin\/plugin\.json: file does not exist/, (t) => t.remove(`${CONV}/${CODEX}`)],

  // javis-skills keeps every requirement
  ['javis-skills: no skills folder', [4, 8], /javis-skills\/skills: skills directory does not exist/, (t) => t.remove(`${SKILLS}/skills`)],
  ['javis-skills: a skill without SKILL.md', [4], /javis-filesystem\/SKILL\.md: file does not exist/, (t) => t.remove(`${SKILLS}/skills/javis-filesystem/SKILL.md`)],
  ['javis-skills: no .mcp.json', [8], /javis-skills\/\.mcp\.json: is not a file \(missing\)/, (t) => t.remove(`${SKILLS}/.mcp.json`)],
  ['javis-skills: no "skills" in the Codex manifest', [8], /"skills" path is missing/, (t) => t.json(`${SKILLS}/${CODEX}`, (d) => { delete d.skills; })],
  ['javis-skills: no "mcpServers" in the Codex manifest', [8], /"mcpServers" path is missing/, (t) => t.json(`${SKILLS}/${CODEX}`, (d) => { delete d.mcpServers; })],
  ['javis-skills: logo file gone', [7], /javis-skills\.svg is not a file/, (t) => t.remove(`${SKILLS}/assets/javis-skills.svg`)],

  // javis-skills has no hooks, in any form
  ['javis-skills: a hooks folder', [10], /javis-skills\/hooks: exists — javis-skills must have no hooks/, (t) => t.write(`${SKILLS}/hooks/hooks.json`, '{}')],
  ['javis-skills: hooks do not excuse missing skills and servers', [4, 8, 10], /skills directory does not exist/, (t) => {
    t.write(`${SKILLS}/hooks/hooks.json`, readFileSync(join(ROOT, HOOKS), 'utf8'));
    t.remove(`${SKILLS}/skills`);
    t.remove(`${SKILLS}/.mcp.json`);
    t.json(`${SKILLS}/${CODEX}`, (d) => { delete d.skills; delete d.mcpServers; });
  }],
  ['javis-skills: "hooks" in the Claude manifest', [10], /"hooks" is declared — javis-skills must have no hooks/, (t) => t.json(`${SKILLS}/${CLAUDE}`, (d) => { d.hooks = {}; })],
  ['javis-skills: "hooks" in the Codex manifest', [10], /"hooks" is declared — javis-skills must have no hooks/, (t) => t.json(`${SKILLS}/${CODEX}`, (d) => { d.hooks = './x.json'; })],
  ['javis-skills: "hooks" in the Claude entry', [10], /plugins\[0\]\.hooks is declared — javis-skills/, (t) => t.entry(CLAUDE_MARKET, 'javis-skills', (e) => { e.hooks = {}; })],
  ['javis-skills: "hooks" in a skill', [10], /frontmatter declares "hooks"/, (t) => t.replace(`${SKILLS}/skills/javis-filesystem/SKILL.md`, 'name: javis-filesystem\n', 'name: javis-filesystem\nhooks:\n  Stop: x\n')],
  ['javis-skills: "hooks" in a command', [10], /commands\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/commands/x.md`, '---\ndescription: x\nhooks:\n  PostToolUse: x\n---\ntext\n')],
  ['javis-skills: "hooks" in an agent', [10], /agents\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/agents/x.md`, '---\nname: x\nhooks:\n  Stop: x\n---\ntext\n')],
  ['javis-skills: "hooks" beside a list that is not indented', [10], /commands\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/commands/x.md`, '---\ndescription: x\nallowed-tools:\n- Bash\n- Read\nhooks:\n  PostToolUse:\n    - matcher: "Write"\n---\ntext\n')],
  ['javis-skills: a quoted "hooks" key', [10], /agents\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/agents/x.md`, '---\r\nname: x\r\n"hooks":\r\n  Stop: x\r\n---\r\ntext\r\n')],
  ['javis-skills: "hooks" in a flow mapping', [10], /agents\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/agents/x.md`, '---\n{name: x, hooks: {Stop: x}}\n---\ntext\n')],
  ['javis-skills: "hooks" where all keys are indented', [10], /commands\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/commands/x.md`, '---\n  description: x\n  hooks:\n    Stop: []\n---\ntext\n')],
  ['javis-skills: "hooks" in a flow mapping over several lines', [10], /agents\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/agents/x.md`, '---\n{ description: "a, hook: {",\n  hooks: {Stop: []} }\n---\ntext\n')],
  ['javis-skills: "hooks" as an explicit key', [10], /commands\/a\/x\.md: frontmatter declares "hooks"/, (t) => t.write(`${SKILLS}/commands/a/x.md`, '---\ndescription: x\n? hooks\n: Stop: []\n---\ntext\n')],
  ['javis-skills: a deeper hooks.json', [10], /javis-filesystem\/hooks\/hooks\.json: exists/, (t) => t.write(`${SKILLS}/skills/javis-filesystem/hooks/hooks.json`, '{}')],
  ['javis-skills: a hook file in the plugin folder', [10], /javis-skills\/hook\.js: exists/, (t) => t.write(`${SKILLS}/hook.js`, '')],

  // a plugin without skills and servers must ship working hooks
  ['javis-conversation: no hooks folder', [4, 8], /javis-conversation\/skills: skills directory does not exist/, (t) => t.remove(`${CONV}/hooks`)],
  ['javis-conversation: hooks.json renamed', [4, 8, 10], /hooks\/hooks\.json: file does not exist/, (t) => t.rename(HOOKS, `${CONV}/hooks/other.json`)],
  ['javis-conversation: hooks.json is not JSON', [10], /hooks\.json: invalid JSON/, (t) => t.write(HOOKS, '{')],
  ['javis-conversation: hooks.json holds no hook', [10], /non-empty "hooks" object/, (t) => t.write(HOOKS, '{"hooks":{}}')],
  ['javis-conversation: an event with no entry', [10], /hooks\.PostToolUse is not a non-empty array/, (t) => t.write(HOOKS, '{"hooks":{"PostToolUse":[]}}')],
  ['javis-conversation: an entry with no handler', [10], /PostToolUse\[0\]\.hooks is not a non-empty array/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].hooks = []; })],
  ['javis-conversation: a broken matcher', [10], /matcher is not a valid pattern/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].matcher = '^mcp__('; })],
  ['javis-conversation: no matcher', [10], /matches every tool call/, (t) => t.json(HOOKS, (d) => { delete d.hooks.PostToolUse[0].matcher; })],
  ['javis-conversation: an empty matcher', [10], /matches every tool call/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].matcher = ''; })],
  ['javis-conversation: a matcher for all', [10], /matches every tool call/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].matcher = '*'; })],
  ['javis-conversation: a pattern for all', [10], /matches every tool call/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].matcher = '.*'; })],
  ['javis-conversation: an unknown event', [10], /hooks\.PostToolUze is not an event/, (t) => t.json(HOOKS, (d) => { d.hooks = { PostToolUze: d.hooks.PostToolUse }; })],
  ['javis-conversation: the Python script is gone', [10], /starts .*javis_conversation\.py, which is not a file/, (t) => t.remove(`${CONV}/scripts/javis_conversation.py`)],
  ['javis-conversation: a handler that is not a command', [10], /expected "command"/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].hooks[0].type = 'prompt'; })],
  ...['60s', '60', 0, -5, null].map((value) => [`javis-conversation: the timeout ${JSON.stringify(value)}`, [10], /hooks\[0\]\.timeout is .* expected a number above 0/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].hooks[0].timeout = value; })]),
  ['javis-conversation: a statusMessage that is no text', [10], /hooks\[0\]\.statusMessage is 5 — expected a string/, (t) => t.json(HOOKS, (d) => { d.hooks.PostToolUse[0].hooks[0].statusMessage = 5; })],
  ['javis-conversation: an empty command', [10], /command is not a non-empty string/, (t) => t.command('')],
  ['javis-conversation: a command outside the plugin', [10], /names no script under/, (t) => t.command('/usr/bin/true')],
  ['javis-conversation: a command naming a missing script', [10], /scripts\/gone is not a file \(missing\)/, (t) => t.command('"${CLAUDE_PLUGIN_ROOT}/scripts/gone"')],
  ['javis-conversation: the script is gone', [10], /scripts\/javis-conversation is not a file \(missing\)/, (t) => t.remove(SCRIPT)],
  ['javis-conversation: the script is not executable', [10], /is not executable/, (t) => t.chmod(SCRIPT, 0o644)],
  ['javis-conversation: the script links out of the plugin', [10], /is outside the plugin directory/, (t) => { t.remove(SCRIPT); t.symlink('../../../scripts/check-manifests.mjs', SCRIPT); t.chmod('scripts/check-manifests.mjs', 0o755); }],
  ['javis-conversation: "hooks" in the Codex manifest', [10], /leave it out, both hosts load/, (t) => t.json(`${CONV}/${CODEX}`, (d) => { d.hooks = './hooks/hooks.json'; })],
  ['javis-conversation: servers shipped but not declared', [8], /"mcpServers" path is missing/, (t) => t.write(`${CONV}/.mcp.json`, '{"mcpServers":{"x":{}}}')],
  ['javis-conversation: skills shipped but not declared', [4, 8], /"skills" path is missing/, (t) => t.write(`${CONV}/skills/x/note.md`, 'x')],
  ['javis-conversation: logo file gone', [7], /javis-conversation\.svg is not a file/, (t) => t.remove(`${CONV}/assets/javis-conversation.svg`)],

  // the documented sparse checkout carries both plugins
  ['README: sparse checkout without javis-conversation', [9], /does not include the plugin body "plugins\/javis-conversation\/"/, (t) => t.replace('README.md', ' --sparse plugins/javis-conversation', '')],
  ['README: sparse checkout without javis-skills', [9], /does not include the plugin body "plugins\/javis-skills\/"/, (t) => t.replace('README.md', ' --sparse plugins/javis-skills', '')],
];

/** Changes that are fine and must keep passing. */
const VALID = [
  ['the tree as it is', () => {}],
  ['a document about hooks in a skill', (t) => t.write(`${SKILLS}/skills/javis-skill-creator/references/hooks.md`, 'How cron hooks work\n')],
  ['a command that only speaks of hooks', (t) => t.write(`${SKILLS}/commands/x.md`, '---\ndescription: about hooks: none\nargument-hint:\n  hooks: x\n---\nhooks:\n')],
  ['a document in a skill that shows frontmatter with hooks', (t) => t.write(`${SKILLS}/skills/javis-skill-creator/references/example.md`, '---\nname: x\nhooks:\n  Stop: []\n---\nexample\n')],
  ['a flow mapping that only speaks of hooks', (t) => t.write(`${SKILLS}/agents/x.md`, '---\n{ description: "x, hooks: none",\n  metadata: {hooks: none} }\n---\ntext\n')],
  ['a hook without a timeout', (t) => t.json(HOOKS, (d) => { delete d.hooks.PostToolUse[0].hooks[0].timeout; })],
  ['a new javis-conversation version, set everywhere', (t) => {
    t.entry(CLAUDE_MARKET, 'javis-conversation', (e) => { e.version = '0.2.0'; });
    for (const m of [CLAUDE, CODEX]) t.json(`${CONV}/${m}`, (d) => { d.version = '0.2.0'; });
  }],
  ['a command with only the variable in quotes', (t) => t.command('"${CLAUDE_PLUGIN_ROOT}"/scripts/javis-conversation')],
  ['a clone under a strict umask', (t) => t.chmod(SCRIPT, 0o700)],
  ['a command with no quotes and an argument', (t) => t.command('${CLAUDE_PLUGIN_ROOT}/scripts/javis-conversation --x')],
];

const work = mkdtempSync(join(tmpdir(), 'test-check-manifests-'));
const problems = [];

/** Runs the validator on a changed copy; returns its exit code, failed checks and output. */
function run(change) {
  const root = mkdtempSync(join(work, 'tree-'));
  for (const path of NEEDED) {
    cpSync(join(ROOT, path), join(root, path), { recursive: true, filter: (p) => !SKIPPED.has(basename(p)) });
  }
  change(editor(root));
  const r = spawnSync(process.execPath, [join(root, 'scripts', 'check-manifests.mjs')], { encoding: 'utf8' });
  rmSync(root, { recursive: true });
  const output = r.stdout + r.stderr;
  return { status: r.status, output, failed: [...output.matchAll(/^ {2}✗ (\d+)\./gm)].map((m) => Number(m[1])) };
}

function test(name, body) {
  try {
    body();
  } catch (err) {
    problems.push(name);
    console.log(`FAIL ${name}: ${err.message}`);
  }
}

try {
  for (const [name, change] of VALID) {
    test(name, () => {
      const r = run(change);
      if (r.status !== 0) throw new Error(`expected a pass, got exit ${r.status}\n${r.output}`);
    });
  }
  for (const [name, checks, reason, change] of BROKEN) {
    test(name, () => {
      const r = run(change);
      if (r.status !== 1) throw new Error(`expected exit 1, got ${r.status}\n${r.output}`);
      if (String(r.failed) !== String(checks)) {
        throw new Error(`expected checks [${checks}] to fail, got [${r.failed}]\n${r.output}`);
      }
      if (!reason.test(r.output)) throw new Error(`no line matches ${reason}\n${r.output}`);
    });
  }
} finally {
  rmSync(work, { recursive: true, force: true });
}

const total = VALID.length + BROKEN.length;
console.log(`test-check-manifests (R1): ${total - problems.length}/${total} cases passed${problems.length ? `, ${problems.length} failed` : ''}`);
process.exit(problems.length ? 1 : 0);
