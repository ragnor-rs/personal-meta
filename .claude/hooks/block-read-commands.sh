#!/bin/bash
# Block sed when used to read files — use Read tool instead.

cmd=$(jq -r '.tool_input.command // ""')

# Extract the first command (before any && or ; or |)
first_cmd=$(echo "$cmd" | sed 's/[;&|].*//' | xargs)

if echo "$first_cmd" | grep -qE '^sed\b'; then
  echo '{"decision":"block","reason":"Use the Read tool with offset/limit instead of sed for reading files."}'
  exit 0
fi

exit 0
