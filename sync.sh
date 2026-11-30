#!/usr/bin/env bash
# 同步 skills/ 到本机各 agent 宿主的 skills 目录。
# 两件事：1) 只读核对全部 SKILL.md 与模板/片段一致；2) 按各宿主布局分发（平铺：skill 目录 + shared）。
#   Claude Code / ZCode / Kimi Code / Codex / Grok CLI / Cursor / Antigravity / DeepSeek Harness（DSH）：平铺到各宿主 skills 目录。
#   DSH 默认使用 ~/.dsh/skills/；设置 DSH_HOME 时使用 $DSH_HOME/skills/。
# 用法：在仓库根目录执行 bash ./sync.sh（维护者环境需 Node >= 22.6）
set -euo pipefail

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) echo "agent-dev v2 is POSIX-only (macOS/Linux); unsupported host: $(uname -s)" >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACK="$ROOT/skills"

node --experimental-strip-types "$PACK/scripts/gen-skill-docs.ts" --check
if find "$PACK" \( -type d -name __pycache__ -o -type f -name '*.py[cod]' \) -print -quit | grep -q .; then
  echo "refuse: Python cache artifacts found under $PACK; remove __pycache__ / *.pyc before sync" >&2
  exit 1
fi

FLAT_ITEMS=(ceo-office pd-plan issue prd pd-review review how why tech-spec issue-split implement ai-review setup-dev prototype handoff shared)

sync_flat() {
  local target_root="$1"
  mkdir -p "$target_root"
  local item
  for item in "${FLAT_ITEMS[@]}"; do
    rsync -a --delete "$PACK/$item" "$target_root/"
  done
  echo "synced (flat)   -> $target_root"
}

# 只同步到已安装的宿主（宿主配置根目录存在才分发）
if [ -d "$HOME/.claude" ]; then
  sync_flat "$HOME/.claude/skills"
else
  echo "skip: ~/.claude 不存在（宿主未安装）"
fi

if [ -d "$HOME/.zcode" ]; then
  sync_flat "$HOME/.zcode/skills"
else
  echo "skip: ~/.zcode 不存在（宿主未安装）"
fi

if [ -d "$HOME/.kimi-code" ]; then
  sync_flat "$HOME/.kimi-code/skills"
else
  echo "skip: ~/.kimi-code 不存在（宿主未安装）"
fi

if [ -d "$HOME/.codex" ]; then
  sync_flat "$HOME/.codex/skills"
else
  echo "skip: ~/.codex 不存在（宿主未安装）"
fi

# Grok CLI 只同步 skills；Cursor 同到 ~/.cursor/skills/（自带内置 skills 在 skills-cursor/，不触碰）。
if [ -d "$HOME/.grok" ]; then
  sync_flat "$HOME/.grok/skills"
else
  echo "skip: ~/.grok 不存在（宿主未安装）"
fi

if [ -d "$HOME/.cursor" ]; then
  sync_flat "$HOME/.cursor/skills"
else
  echo "skip: ~/.cursor 不存在（宿主未安装）"
fi

# Antigravity 当前全局目录；兼容已有旧版 IDE skills 目录。
if [ -d "$HOME/.gemini/config" ] || [ -d "$HOME/.gemini/antigravity" ] || [ -d "$HOME/.gemini/antigravity-ide" ] || [ -d "$HOME/.gemini/antigravity-cli" ]; then
  sync_flat "$HOME/.gemini/config/skills"
else
  echo "skip: Antigravity 配置目录不存在（宿主未安装）"
fi
if [ -d "$HOME/.gemini/antigravity" ]; then
  sync_flat "$HOME/.gemini/antigravity/skills"
fi

# DeepSeek Harness（DSH）同步 skills。
DSH_ROOT="${DSH_HOME:-$HOME/.dsh}"
if [ -d "$DSH_ROOT" ]; then
  sync_flat "$DSH_ROOT/skills"
else
  echo "skip: $DSH_ROOT 不存在（宿主未安装）"
fi

# 安装三宿主 session 自动命名 hooks；合并配置，不覆盖已有 hooks。
install_title_hooks() {
  local host="$1"
  local target_root="$2"
  python3 "$target_root/shared/scripts/install_host_hooks.py" \
    --host "$host" --script "$target_root/shared/scripts/session_title.py"
}
if [ -d "$HOME/.claude" ]; then install_title_hooks claude "$HOME/.claude/skills"; fi
if [ -d "$HOME/.zcode" ]; then install_title_hooks zcode "$HOME/.zcode/skills"; fi
if [ -d "$HOME/.codex" ]; then install_title_hooks codex "$HOME/.codex/skills"; fi
