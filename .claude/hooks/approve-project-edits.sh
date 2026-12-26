#!/bin/bash
# Auto-approve Edit operations for files within the project directory

PROJECT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"

# Read JSON input from stdin
input=$(cat)

# Extract the file_path using jq
file_path=$(echo "$input" | /usr/local/bin/jq -r '.tool_input.file_path // empty')

# Canonicalize path to prevent traversal attacks (/../../../etc/passwd)
real_path=$(realpath "$file_path" 2>/dev/null)

# Check if canonicalized path starts with project directory
if [[ -n "$real_path" && "$real_path" == "$PROJECT_DIR"* ]]; then
  cat << 'EOF'
{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow","permissionDecisionReason":"project file edit auto-approved"}}
EOF
  exit 0
fi

# No decision = proceed to normal approval flow
exit 0
