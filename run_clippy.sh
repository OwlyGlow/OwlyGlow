#!/usr/bin/env bash
set -euo pipefail

# If you save this in your path under the name "cargo-zclippy" (or whatever
# name you like), then you can run it as "cargo zclippy" from the shell prompt.
#
# If your text editor has rust-analyzer integration, you can also use this new
# command as a replacement for "cargo check" or "cargo clippy" and see clippy
# warnings and errors right in the editor.
# In vscode, this setting is Rust-analyzer>Check On Save:Command

# NB: the CI runs the full feature powerset, so, it catches slightly more errors
# at the expense of longer runtime. This script is used by developers, so, don't
# do that here.

thisscript="${BASH_SOURCE[0]}"
thisscript_dir="$(dirname "$thisscript")"
CLIPPY_COMMON_ARGS="$( source .neon_clippy_args; echo "$CLIPPY_COMMON_ARGS")"

# OwlyGlow: proxy's 'rest_broker' feature needs the private neondatabase/subzero crate.
# While proxy/Cargo.toml points subzero-core at the in-tree stub, that feature cannot
# compile, so enable every workspace feature except it (as the Linux CI does).
if grep -q '^subzero-core = { path = "../libs/proxy/subzero_core"' proxy/Cargo.toml 2>/dev/null; then
    FEATURES="$(cargo metadata --locked --no-deps --format-version 1 | jq -r '
        [.packages[] | .name as $pkg | .features | keys[]
         | select(. != "default") | "\($pkg)/\(.)" | select(. != "proxy/rest_broker")]
        | join(",")')"
    exec cargo clippy --features "$FEATURES" $CLIPPY_COMMON_ARGS
fi
exec cargo clippy --all-features $CLIPPY_COMMON_ARGS
