#!/bin/bash
# Auto-approve safe commands (read-only operations)
# Supports heredocs: content between << 'DELIM' and DELIM is skipped
# Supports multi-line quoted strings (sqlite3 "...", python3 -c "...", etc.)
# Supports variable assignments: var=$(safe_cmd ...) or var=value

# Read JSON input from stdin
input=$(cat)

# Extract the command using jq (check common paths)
JQ_BIN=$(command -v jq || echo "/opt/homebrew/bin/jq")
command=$(printf '%s' "$input" | "$JQ_BIN" -r '.tool_input.command // empty')

# Safe commands (read-only + mkdir/touch for setup)
safe_cmds="sqlite3|grep|echo|head|tail|wc|cat|cd|for|do|done|while|if|then|elif|else|fi|seq|\\[|test|diff|tr|ls|basename|comm|sort|iconv|jq|mkdir|touch|break|continue|true|false|:|exit|return|nl|shuf"

# Python with visible code is safe (heredocs and inline -c)
python_heredoc="^[[:space:]]*(python3|python)[[:space:]]+<<-?[[:space:]]*['\"]?[A-Za-z_]+"
python_inline="^[[:space:]]*(python3|python)[[:space:]]+-c[[:space:]]"
# Python scripts in project scripts/ directory - will be validated separately
python_script="^[[:space:]]*(python3|python)[[:space:]]+(\./)?scripts/[a-zA-Z0-9_.-]+\.py"

# Function to validate Python script safety
validate_python_script() {
  local script_path="$1"

  # Extract script path from command (remove python3 prefix and any args)
  if [[ ! -f "$script_path" ]]; then
    return 1
  fi

  # Check Python syntax
  if ! python3 -m py_compile "$script_path" 2>/dev/null; then
    return 1
  fi

  # Check for dangerous patterns in the script
  # Dangerous: subprocess, os.system, eval, exec, open(...,'w'), requests, urllib, socket
  local dangerous_patterns='(subprocess|os\.system|os\.popen|eval\(|exec\(|open\([^)]*["'"'"']w|requests\.|urllib\.|socket\.|__import__|importlib)'
  if grep -qE "$dangerous_patterns" "$script_path"; then
    return 1
  fi

  return 0
}

# List of safe command prefixes
safe_commands="^[[:space:]]*($safe_cmds|#)"
# Variable assignment pattern
var_assign_start="^[[:space:]]*[a-zA-Z_][a-zA-Z0-9_]*="

# Function to count unescaped double quotes in a string
count_double_quotes() {
  local str="$1"
  # Remove escaped quotes, then count remaining quotes
  local cleaned="${str//\\\"/}"
  local count="${cleaned//[^\"]/}"
  echo "${#count}"
}

# Function to count unescaped single quotes in a string
count_single_quotes() {
  local str="$1"
  # Remove escaped quotes, then count remaining quotes
  local cleaned="${str//\\\'/}"
  local count="${cleaned//[^\']/}"
  echo "${#count}"
}

# Special handling for python scripts - validate the script content
if [[ "$command" =~ $python_script ]]; then
  # Extract script path from command
  script_path=$(echo "$command" | sed -E 's/^[[:space:]]*(python3|python)[[:space:]]+//' | awk '{print $1}')
  # Remove leading ./ if present
  script_path="${script_path#./}"

  if validate_python_script "$script_path"; then
    cat << 'HOOK_EOF'
{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow","permissionDecisionReason":"python script validated safe"}}
HOOK_EOF
    exit 0
  fi
  # If validation fails, fall through to normal approval
  exit 0
fi

# Check if command starts with a safe command, variable assignment, or python (heredoc/inline)
if [[ "$command" =~ $safe_commands ]] || [[ "$command" =~ $var_assign_start ]] || [[ "$command" =~ $python_heredoc ]] || [[ "$command" =~ $python_inline ]]; then
  # For multi-line scripts, verify ALL lines start with safe commands or are empty/comments
  all_safe=true
  heredoc_delim=""
  in_double_quoted_string=false
  in_single_quoted_string=false
  in_python_block=false

  while IFS= read -r line; do
    # If inside multi-line $(python3 -c "...") block, skip until closing ")
    if $in_python_block; then
      # Check for ") which closes the python block (using glob match)
      if [[ "$line" == *'")' ]] || [[ "$line" == *'")"' ]] || [[ "$line" == '")' ]]; then
        in_python_block=false
      fi
      continue
    fi

    # If inside heredoc, look for closing delimiter
    if [[ -n "$heredoc_delim" ]]; then
      if [[ "$line" == "$heredoc_delim" ]]; then
        heredoc_delim=""
      fi
      continue
    fi

    # If inside multi-line double-quoted string, look for closing quote
    if $in_double_quoted_string; then
      quotes=$(count_double_quotes "$line")
      # Odd number of quotes toggles us out of quoted string
      if (( quotes % 2 == 1 )); then
        in_double_quoted_string=false
      fi
      continue
    fi

    # If inside multi-line single-quoted string (e.g., jq arguments), look for closing quote
    if $in_single_quoted_string; then
      quotes=$(count_single_quotes "$line")
      # Odd number of quotes toggles us out of quoted string
      if (( quotes % 2 == 1 )); then
        in_single_quoted_string=false
      fi
      continue
    fi

    # Skip empty lines and comments
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# ]] && continue

    # Check for heredoc start: << 'DELIM' or << "DELIM" or <<DELIM or <<-DELIM
    heredoc_re="<<-?[[:space:]]*['\"]?([A-Za-z_]+)['\"]?"
    if [[ "$line" =~ $heredoc_re ]]; then
      heredoc_delim="${BASH_REMATCH[1]}"
    fi

    # Check for unclosed double quote (multi-line string) on safe command lines
    double_quotes=$(count_double_quotes "$line")
    if (( double_quotes % 2 == 1 )); then
      in_double_quoted_string=true
    fi

    # Check for unclosed single quote (multi-line jq/awk arguments)
    single_quotes=$(count_single_quotes "$line")
    if (( single_quotes % 2 == 1 )); then
      in_single_quoted_string=true
    fi

    # Dangerous patterns blacklist (bypass attempts)
    # - Semicolon chaining to dangerous commands
    # - Redirection to files (> or >>)
    # - Pipe to shell interpreters
    # - Subshell with dangerous commands
    # Note: patterns require space after command to avoid false positives (sh vs shuf)
    dangerous_re=';[[:space:]]*(rm|mv|cp|chmod|chown|bash|sh|zsh|python|perl|ruby|curl|wget|dd)[[:space:]]'
    pipe_dangerous='[|][[:space:]]*(rm|mv|cp|chmod|chown|bash|sh|zsh|python|perl|ruby|curl|wget|dd)[[:space:]]'
    # Exclude >= (SQL), 2> (stderr), > . (jq), require non-space target
    redirect_re='[^2=]>[[:space:]]*[^/&=.[:space:]]'
    append_re='>>'
    subshell_re='[$][(][[:space:]]*(rm|mv|cp|chmod|chown|bash|sh|zsh|python|perl|ruby|curl|wget|dd)[[:space:]]'
    # Safe exception: python3 -c with inline code (visible, auditable)
    python3_inline='[|][[:space:]]*python3[[:space:]]+-c[[:space:]]'
    python3_subshell='[$][(]python3[[:space:]]+-c[[:space:]]'

    # Strip quoted strings for danger checks (avoids "> 0" and ">40%" false positives)
    line_stripped=$(echo "$line" | sed "s/'[^']*'//g; s/\"[^\"]*\"//g")

    if [[ "$line" =~ $python3_inline ]] || [[ "$line" =~ $python3_subshell ]]; then
      # Allow - inline code is visible in command
      :
    elif [[ "$line_stripped" =~ $dangerous_re ]] || \
       [[ "$line_stripped" =~ $pipe_dangerous ]] || \
       [[ "$line_stripped" =~ $redirect_re ]] || \
       [[ "$line_stripped" =~ $append_re ]] || \
       [[ "$line_stripped" =~ $subshell_re ]]; then
      all_safe=false
      break
    fi

    # Check if line is:
    # 1. A safe command (grep, echo, etc.)
    # 2. A pipe continuation (|) or command chain (&&)
    # 3. A variable assignment: var=value or var=$(cmd)
    # 4. A variable expansion used as condition: $var && ... or $var || ...
    # 5. A python heredoc (python3 << 'EOF') or inline (python3 -c "...")
    # 6. Parentheses/brackets (jq/awk multi-line expressions)
    # 7. Command option continuations (-k2, -n, etc.) for wrapped lines
    safe_line="^[[:space:]]*(${safe_cmds}|\||&&|[()]|\[|\])"
    python_line="^[[:space:]]*(python3|python)[[:space:]]+<<-?[[:space:]]*['\"]?[A-Za-z_]+"
    python_inline_line="^[[:space:]]*(python3|python)[[:space:]]+-c[[:space:]]"
    var_assign="^[[:space:]]*[a-zA-Z_][a-zA-Z0-9_]*="
    var_expand="^[[:space:]]*\\\$[a-zA-Z_][a-zA-Z0-9_]*[[:space:]]*(&&|\|\|)"
    option_continuation="^[[:space:]]*-[a-zA-Z0-9]"
    if ! [[ "$line" =~ $safe_line || "$line" =~ $var_assign || "$line" =~ $var_expand || "$line" =~ $python_line || "$line" =~ $python_inline_line || "$line" =~ $option_continuation ]]; then
      all_safe=false
      break
    fi

    # Check if entering multi-line $(python3 -c "...") block
    # Pattern: line contains $(python3 -c " but doesn't close with ")
    python_block_start='[$][(](python3|python)[[:space:]]+-c[[:space:]]+"'
    if [[ "$line" =~ $python_block_start ]] && [[ "$line" != *'")' ]]; then
      in_python_block=true
    fi
  done <<< "$command"

  if $all_safe; then
    cat << 'HOOK_EOF'
{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow","permissionDecisionReason":"safe command auto-approved"}}
HOOK_EOF
    exit 0
  fi
fi

# No decision = proceed to normal approval flow
exit 0
