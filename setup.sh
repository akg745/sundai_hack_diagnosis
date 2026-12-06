#!/usr/bin/env bash
# Copies the agent and command definitions into .claude/ so Claude Code finds them.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p .claude/agents .claude/commands
cp claude-config/agents/*.md .claude/agents/
cp claude-config/commands/*.md .claude/commands/
echo "Installed $(ls .claude/agents | wc -l | tr -d ' ') agents and $(ls .claude/commands | wc -l | tr -d ' ') command into .claude/"
