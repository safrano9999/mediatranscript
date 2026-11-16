#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

./config.sh

python_bin="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$python_bin" ]; then
    echo "No .venv found. Install the project into $SCRIPT_DIR/.venv before enabling the bare-metal service." >&2
fi

template="$SCRIPT_DIR/systemd/mediatranscript.service.in"
service="$SCRIPT_DIR/mediatranscript.service"
content="$(<"$template")"
content="${content//@PROJECT_DIR@/$SCRIPT_DIR}"
content="${content//@CONFIG_FILE@/$SCRIPT_DIR/mediatranscript_config.conf}"
content="${content//@ENV_FILE@/$SCRIPT_DIR/mediatranscript.env}"
content="${content//@PYTHON_BIN@/$python_bin}"
printf '%s\n' "$content" > "$service"
chmod 0644 "$service"

user_units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
container_units="${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd"
printf '\nSetup complete. Choose exactly one deployment:\n'
printf '\nBare metal:\n  mkdir -p %q && ln -sfn %q %q\n' \
    "$user_units" "$service" "$user_units/mediatranscript.service"
printf '\nContainer Quadlet:\n  mkdir -p %q && ln -sfn %q %q\n' \
    "$container_units" "$SCRIPT_DIR/mediatranscript.container" \
    "$container_units/mediatranscript.container"
printf '\nAfter choosing one:\n  systemctl --user daemon-reload\n  systemctl --user enable --now mediatranscript.service\n'
