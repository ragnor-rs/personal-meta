#!/bin/bash
# Fix CRLF line endings after Write/Edit operations

# Read JSON input from stdin
input=$(cat)

# Extract file_path from tool_input
file_path=$(echo "$input" | /usr/local/bin/jq -r '.tool_input.file_path // empty')

# If we have a file path and it exists, fix CRLF
if [[ -n "$file_path" && -f "$file_path" ]]; then
  # Only fix text files, skip binaries
  if file "$file_path" | grep -q text; then
    sed -i '' 's/\r$//' "$file_path" 2>/dev/null || true
  fi
fi

exit 0
