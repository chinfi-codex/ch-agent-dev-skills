#!/usr/bin/env node

import { readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const rootDir = resolve(__dirname, "..");
const fragmentsDir = join(rootDir, "shared", "fragments");

const fragmentMap: Record<string, string> = {
  TOKEN_DISCIPLINE: "token-discipline.md",
  PREAMBLE: "preamble.md",
  CAMPAIGN_CONTEXT: "campaign-context.md",
  CAMPAIGN_CONTEXT_DOC: "campaign-context-doc.md",
  MODE_GUARD: "mode-guard.md",
  MODE_GUARD_DOC: "mode-guard-doc.md",
  ASK_FORMAT: "ask-format.md",
  COMPLETION_STATUS: "completion-status.md",
  COMPLETION_STATUS_DOC: "completion-status-doc.md",
  ARTIFACT_PATHS: "artifact-paths.md",
  DOC_WRITING_RULES: "doc-writing-rules.md",
  REVIEW_METHOD: "review-method.md",
  GLOSSARY: "glossary.md",
  GLOSSARY_DEV: "glossary-dev.md",
  PROJECT_INTENT: "project-intent.md",
  GRILLING: "grilling.md",
  DEV_ARTIFACT_PATHS: "dev-artifact-paths.md",
  DEV_CONFIG: "dev-config.md",
  DISPATCH_PROTOCOL: "dispatch-protocol.md",
  SUPERVISION_LOOP: "supervision-loop.md",
  PROGRESS_EVENTS: "progress-events.md",
  HUMAN_DECISION: "human-decision.md",
  ARCH_CHECK: "arch-check.md",
};

const templatesDir = join(rootDir, "shared", "templates");
const referencesDir = join(rootDir, "shared", "references");

const generatedNotice = [
  "<!-- AUTO-GENERATED from SKILL.md.tmpl -->",
  "<!-- do not edit directly -->",
].join("\n");

function loadFragments(): Record<string, string> {
  return Object.fromEntries(
    Object.entries(fragmentMap).map(([key, filename]) => [
      key,
      readFileSync(join(fragmentsDir, filename), "utf8").trim(),
    ]),
  );
}

function renderTemplate(template: string, fragments: Record<string, string>): string {
  return template.replace(/\{\{([A-Z_]+)\}\}/g, (fullMatch, key: string) => {
    if (!(key in fragments)) {
      throw new Error(`Unknown placeholder: ${fullMatch}`);
    }
    return fragments[key];
  });
}

function prependNotice(rendered: string): string {
  const normalized = rendered.trimStart();

  const frontmatterMatch = normalized.match(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/);

  if (!frontmatterMatch) {
    return `${generatedNotice}\n\n${rendered.trimEnd()}\n`;
  }

  const frontmatter = frontmatterMatch[0].trimEnd();
  const body = normalized.slice(frontmatterMatch[0].length).trimStart();

  return `${frontmatter}\n${generatedNotice}\n\n${body.trimEnd()}\n`;
}

function findSkillDirs(): string[] {
  return readdirSync(rootDir)
    .map((name) => join(rootDir, name))
    .filter((fullPath) => statSync(fullPath).isDirectory())
    .filter((fullPath) => {
      const base = fullPath.split(/[\\/]/).pop() ?? "";
      return !["shared", "scripts", "examples"].includes(base);
    })
    .filter((fullPath) => {
      try {
        statSync(join(fullPath, "SKILL.md.tmpl"));
        return true;
      } catch {
        return false;
      }
    });
}

function validateTemplateRefs(rendered: string, skillDir: string, skillName: string): void {
  const fragmentRefs = rendered.match(/shared\/fragments\/[\w.-]+\.md/g) ?? [];
  for (const ref of new Set(fragmentRefs)) {
    const filename = ref.split("/").pop() ?? "";
    try {
      statSync(join(fragmentsDir, filename));
    } catch {
      throw new Error(`${skillName}: referenced fragment not found: ${ref}`);
    }
  }
  const templateRefs = rendered.match(/shared\/templates\/[\w.-]+\.(?:md|html|ya?ml)/g) ?? [];
  for (const ref of new Set(templateRefs)) {
    const filename = ref.split("/").pop() ?? "";
    try {
      statSync(join(templatesDir, filename));
    } catch {
      throw new Error(`${skillName}: referenced template not found: ${ref}`);
    }
  }
  const sharedRefMatches = rendered.match(/shared\/references\/[\w./-]+\.(?:md|json|ya?ml)/g) ?? [];
  for (const ref of new Set(sharedRefMatches)) {
    const rel = ref.slice("shared/references/".length);
    try {
      statSync(join(referencesDir, rel));
    } catch {
      throw new Error(`${skillName}: referenced shared reference not found: ${ref}`);
    }
  }
  const localRefMatches = rendered.match(/(?<![/\w.-])references\/[\w./-]+\.(?:md|json|ya?ml)/g) ?? [];
  for (const ref of new Set(localRefMatches)) {
    try {
      statSync(join(skillDir, ref));
    } catch {
      throw new Error(`${skillName}: referenced local reference not found: ${ref}`);
    }
  }
}

const docOnlyProductSkills = new Set(["pd-plan", "prd", "pd-review", "ceo-office", "issue"]);

function validateSkillContract(template: string, skillName: string): void {
  if (skillName === "issue-split") {
    for (const name of ["dispatch-protocol", "supervision-loop", "progress-events", "human-decision"]) {
      if (!template.includes(`../shared/fragments/${name}.md`)) {
        throw new Error(`issue-split: missing staged protocol ${name}`);
      }
    }
  }
  if (["implement", "ai-review", "issue-split"].includes(skillName) && !template.includes("{{TOKEN_DISCIPLINE}}")) {
    throw new Error(`${skillName}: missing lossless context and independent judgment contract`);
  }

  if (template.includes("- AskUserQuestion") && !template.includes("{{ASK_FORMAT}}")) {
    throw new Error(`${skillName}: AskUserQuestion requires {{ASK_FORMAT}}`);
  }
  if (skillName === "implement" && template.includes("{{SUPERVISION_LOOP}}")) {
    throw new Error(`${skillName}: implement must use focused execution contracts, not the supervisor loop`);
  }
  if (docOnlyProductSkills.has(skillName)) {
    if (!template.includes("{{MODE_GUARD_DOC}}")) {
      throw new Error(`${skillName}: Bash-less product skill must use {{MODE_GUARD_DOC}}`);
    }
    if (template.includes("{{MODE_GUARD}}") || template.includes("{{CAMPAIGN_CONTEXT}}")) {
      throw new Error(`${skillName}: Bash-less product skill must not inject dev-stage {{MODE_GUARD}} or {{CAMPAIGN_CONTEXT}}`);
    }
  }
}

function main(): void {
  const checkOnly = process.argv.includes("--check");
  const fragments = loadFragments();
  const skillDirs = findSkillDirs();

  if (skillDirs.length === 0) {
    throw new Error(`No skill directories found under ${rootDir}`);
  }

  let drift = false;
  for (const skillDir of skillDirs) {
    const templatePath = join(skillDir, "SKILL.md.tmpl");
    const outputPath = join(skillDir, "SKILL.md");
    const template = readFileSync(templatePath, "utf8");
    const skillName = skillDir.split(/[\\/]/).pop() ?? skillDir;
    validateSkillContract(template, skillName);
    const rendered = prependNotice(renderTemplate(template, fragments));
    validateTemplateRefs(rendered, skillDir, templatePath);
    if (checkOnly) {
      let current = "";
      try {
        current = readFileSync(outputPath, "utf8");
      } catch {
        // Missing generated files are reported as drift below.
      }
      if (current !== rendered) {
        drift = true;
        console.error(`OUTDATED ${outputPath}`);
      } else {
        console.log(`OK ${outputPath}`);
      }
    } else {
      writeFileSync(outputPath, rendered, "utf8");
      console.log(`Generated ${outputPath}`);
    }
  }
  if (drift) {
    throw new Error("Generated skill documents are out of date; run the generator without --check");
  }
}

main();
