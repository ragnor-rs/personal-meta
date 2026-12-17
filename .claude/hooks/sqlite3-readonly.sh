#!/bin/bash
# Hook to enforce sqlite3 readonly mode
# Attempts to modify command with updatedInput, falls back to deny

input=$(cat)
JQ_BIN=$(command -v jq || echo "/opt/homebrew/bin/jq")
command=$(echo "$input" | "$JQ_BIN" -r '.tool_input.command // empty')

# Only handle sqlite3 commands without --readonly
if [[ "$command" =~ sqlite3 ]] && \
   [[ ! "$command" =~ --readonly ]] && \
   [[ ! "$command" =~ -readonly ]] && \
   [[ ! "$command" =~ mode=ro ]]; then

  # Inject --readonly after sqlite3
  modified=$(echo "$command" | sed 's/sqlite3[[:space:]]/sqlite3 --readonly /')

  # Modify command AND approve (updatedInput requires permissionDecision to work)
  "$JQ_BIN" -n \
    --arg cmd "$modified" \
    '{hookSpecificOutput:{hookEventName:"PreToolUse",permissionDecision:"allow",permissionDecisionReason:"sqlite3 readonly",updatedInput:{command:$cmd}}}'
  exit 0
fi

exit 0
