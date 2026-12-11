#!/usr/bin/env node

const { spawnSync } = require("node:child_process");
const { join, resolve } = require("node:path");

const root = resolve(__dirname, "..");
const isWindows = process.platform === "win32";

const command = isWindows ? "powershell.exe" : "bash";
const args = isWindows
  ? ["-ExecutionPolicy", "Bypass", "-File", join(root, "sync.ps1"), ...process.argv.slice(2)]
  : [join(root, "sync.sh"), ...process.argv.slice(2)];

const result = spawnSync(command, args, { stdio: "inherit" });

if (result.error) {
  console.error(result.error.message);
  process.exit(1);
}

if (result.status === null) {
  process.exit(1);
}

process.exit(result.status);
