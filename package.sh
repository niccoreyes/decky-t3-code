#!/bin/bash
# Builds the plugin and makes out/<name>.zip for Decky's "Install plugin from ZIP".
set -e
cd "$(dirname "$(readlink -f "$0")")"
name=$(basename "$PWD")
node node_modules/rollup/dist/bin/rollup -c --silent
python3 - "$name" <<'P'
import os, sys, zipfile
name = sys.argv[1]
os.makedirs("out", exist_ok=True)
with zipfile.ZipFile(f"out/{name}.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for f in ("dist/index.js", "main.py", "live.py", "machines.py", "plugin.json", "package.json", "README.md", "LICENSE"):
        z.write(f, f"{name}/{f}")
P
echo "out/$name.zip"
