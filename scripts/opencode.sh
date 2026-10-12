#!/usr/bin/env sh
# Start OpenCode in this repo without loading .claude/skills, which is a symlink to
# .agents/skills: OpenCode reads both paths and requires unique skill names.
OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1 exec opencode "$@"
