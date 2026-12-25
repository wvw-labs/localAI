#!/usr/bin/env bash
# Clone anthropics/skills and copy only selected skills into your own skills folder.
#
# Usage:
#   ./install-skills.sh [-d DEST] [skill ...]
#
# Examples:
#   ./install-skills.sh                          # docx xlsx pptx pdf -> ~/.claude/skills
#   ./install-skills.sh docx pdf                 # only docx and pdf
#   ./install-skills.sh -d ~/my-skills xlsx      # custom destination
#
# Options:
#   -d DEST   destination folder (default: ~/.claude/skills)
#   -h        show this help

set -euo pipefail

REPO_URL="https://github.com/anthropics/skills.git"
DEFAULT_SKILLS=(docx xlsx pptx pdf)
DEST="$HOME/.claude/skills"

usage() {
  sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
}

while getopts ":d:h" opt; do
  case "$opt" in
    d) DEST="$OPTARG" ;;
    h) usage; exit 0 ;;
    :) echo "Option -$OPTARG requires an argument" >&2; exit 1 ;;
    \?) echo "Unknown option: -$OPTARG" >&2; usage >&2; exit 1 ;;
  esac
done
shift $((OPTIND - 1))

# Remaining args are skill names; fall back to defaults if none given
if [[ $# -gt 0 ]]; then
  SKILLS=("$@")
else
  SKILLS=("${DEFAULT_SKILLS[@]}")
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "Cloning $REPO_URL ..."
git clone --depth 1 --quiet "$REPO_URL" "$TMP_DIR/skills-repo"

mkdir -p "$DEST"

for skill in "${SKILLS[@]}"; do
  src="$TMP_DIR/skills-repo/skills/$skill"
  if [[ ! -d "$src" ]]; then
    echo "Skipping '$skill': not found in repo" >&2
    continue
  fi
  # Replace any existing copy so removed files don't linger
  rm -rf "${DEST:?}/$skill"
  cp -R "$src" "$DEST/$skill"
  echo "Installed: $skill -> $DEST/$skill"
done

echo "Done."
