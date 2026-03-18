#!/bin/bash
# Blocks edits to sensitive files: .env, *.db, data/ directory

FILE_PATH=$(echo "$CLAUDE_TOOL_INPUT" | python -c "import sys,json; d=json.load(sys.stdin); print(d.get('file_path', d.get('command', '')))" 2>/dev/null)

if [[ "$FILE_PATH" == *".env"* ]] || [[ "$FILE_PATH" == *".db"* ]] || [[ "$FILE_PATH" == *"data/"* ]]; then
  echo "BLOCKED: Cannot edit sensitive file: $FILE_PATH" >&2
  exit 2
fi

exit 0
