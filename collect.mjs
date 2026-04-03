#!/usr/bin/env node
/**
 * @okrapdf/collector — agent harness for PDF collection → Docling extraction → Obsidian wiki
 *
 * Usage:
 *   node collect.mjs "https://arxiv.org/list/cs.AI/recent"
 *   node collect.mjs "SEC 10-K filings for NVIDIA 2023-2025" --topics topics.txt
 *   node collect.mjs ./local-pdfs/ --name "my-research"
 */
import { query } from "@anthropic-ai/claude-agent-sdk";
import { readFileSync, mkdirSync, existsSync, readdirSync } from "fs";
import { join, resolve } from "path";
import { parseArgs } from "util";
import { execSync } from "child_process";

// ── CLI args ──────────────────────────────────────────────────
const { values: args, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    name: { type: "string", short: "n", default: "" },
    topics: { type: "string", short: "t", default: "" },
    output: { type: "string", short: "o", default: "./collections" },
    model: { type: "string", short: "m", default: "" },
    verbose: { type: "boolean", short: "v", default: false },
  },
});

const task = positionals.join(" ");
if (!task) {
  console.error(`Usage: collector <url|query|path> [options]

Options:
  -n, --name      Task name (default: derived from input)
  -t, --topics    Path to topics file (one per line)
  -o, --output    Parent dir for output (default: ./collections)
  -m, --model     Claude model override
  -v, --verbose   Show raw SDK events`);
  process.exit(1);
}

// ── Dirs ──────────────────────────────────────────────────────
const taskName =
  args.name ||
  task.replace(/https?:\/\//, "").replace(/[^a-zA-Z0-9]+/g, "-").slice(0, 40).replace(/-$/, "");

const taskDir = resolve(args.output, taskName);
const rawDir = join(taskDir, "raw");
const extractedDir = join(taskDir, "extracted");
const vaultDir = join(taskDir, "vault");

for (const d of [rawDir, extractedDir, vaultDir]) mkdirSync(d, { recursive: true });

// ── System prompt ─────────────────────────────────────────────
const systemPromptPath = new URL("./system.md", import.meta.url);
const systemPrompt = readFileSync(systemPromptPath, "utf8");

let topicsSection = "";
if (args.topics && existsSync(args.topics)) {
  topicsSection = `\n\nCustom topics (use these instead of defaults):\n${readFileSync(args.topics, "utf8").trim()}`;
}

const prompt = `
TASK: ${task}

Working directory: ${taskDir}
- raw/       → ${rawDir}
- extracted/ → ${extractedDir}
- vault/     → ${vaultDir}
${topicsSection}

Execute the full pipeline: explore → download → extract → build vault → compile wiki → open in Obsidian → report.
`.trim();

// ── Banner ────────────────────────────────────────────────────
const dim = (s) => `\x1b[2m${s}\x1b[0m`;
const bold = (s) => `\x1b[1m${s}\x1b[0m`;
const green = (s) => `\x1b[32m${s}\x1b[0m`;
const cyan = (s) => `\x1b[36m${s}\x1b[0m`;

console.log(`\n${bold("@okrapdf/collector")}`);
console.log(`${dim("Task:")}  ${taskName}`);
console.log(`${dim("Dir:")}   ${taskDir}`);
console.log(`${dim("Input:")} ${task}\n`);

// ── Agent loop ────────────────────────────────────────────────
const queryOpts = {
  allowedTools: ["Bash", "Read", "Write", "Edit", "Glob", "Grep"],
  permissionMode: "acceptEdits",
  systemPrompt,
  cwd: taskDir,
};
if (args.model) queryOpts.model = args.model;

let stepCount = 0;
let toolCount = 0;

for await (const msg of query({ prompt, options: queryOpts })) {
  const t = msg.type;

  if (args.verbose) {
    process.stderr.write(dim(`[${t}] `));
  }

  // Assistant text — the agent's thinking/narration
  if (t === "assistant" && msg.message) {
    const text = typeof msg.message === "string"
      ? msg.message
      : msg.message.content?.map((b) => b.text || "").join("") || "";
    if (text) {
      stepCount++;
      // Print first line of each assistant turn as a status line
      const firstLine = text.split("\n")[0].slice(0, 120);
      process.stderr.write(`${cyan(`[${stepCount}]`)} ${firstLine}\n`);
    }
  }

  // Tool use — show which tool the agent is calling
  if (t === "user" && msg.message) {
    // tool_result messages come back as "user" type
    toolCount++;
  }

  // Result — done
  if (t === "result") {
    const ok = msg.subtype === "success";
    console.log(ok ? green("\n✅ Collection complete.") : "\n❌ Agent failed.");

    if (ok) {
      // Report stats
      const count = (dir) => {
        try { return readdirSync(dir).filter((f) => !f.startsWith(".")).length; } catch { return 0; }
      };
      const size = (dir) => {
        try { return execSync(`du -sh "${dir}" 2>/dev/null`).toString().split("\t")[0].trim(); } catch { return "?"; }
      };

      console.log(`\n${dim("PDFs downloaded:")}  ${count(rawDir)} (${size(rawDir)})`);
      console.log(`${dim("Docs extracted:")}   ${count(join(vaultDir, "documents"))}`);
      console.log(`${dim("Wiki articles:")}    ${count(join(vaultDir, "wiki"))}`);
      console.log(`${dim("Agent steps:")}      ${stepCount} turns, ${toolCount} tool calls`);
      console.log(`\n${dim("Vault:")} ${vaultDir}`);

      // Open in Obsidian
      try {
        execSync(`open "obsidian://open?path=${encodeURIComponent(resolve(vaultDir))}"`, { stdio: "ignore" });
        console.log(`${dim("Opened in Obsidian.")}`);
      } catch {
        console.log(`${dim("Open manually:")} obsidian open ${vaultDir}`);
      }
    } else {
      console.error(dim("Error:"), msg.errors || msg.result || "unknown");
      process.exit(1);
    }
  }
}
