#!/usr/bin/env bash
# Verifies the built release tarball. Run after `make`.
#
# Guards:
#   1. Expected payload: launcher, agent-browser in the top-level bin/ (the
#      only directory Rune publishes onto PATH), config.yaml, license,
#      electron runtime, and none of upstream's agent skills.
#   2. Only the executables that must be executed carry an exec bit (older
#      Rune releases copy every executable onto PATH), and the launcher is
#      the last one, so it owns the terminal-browser name on PATH there.
#   3. Patched JS disables setup, keeps writable output under Rune data, and
#      gives the browser viewport square corners and no padding or border,
#      throttles pages while the terminal is not focused, and opens page
#      dialogs and app links as Rune prompts, and reports local network access
#      as granted.
#   4. The launcher uses only the supplied absolute Rune data directory, except
#      for sockets, whose paths must fit the platform's limit, and caps the
#      frame rate unless the caller chose one.
#   5. On darwin hosts, the macOS app's signature still verifies.
set -euo pipefail

TAR="${TAR:-browser.tar.gz}"
TARGET_OS="${TARGET_OS:-$(uname | tr '[:upper:]' '[:lower:]')}"

[ -f "$TAR" ] || { echo "error: $TAR not found; run 'make' first" >&2; exit 1; }

members="$(tar -tzf "$TAR")"

case "$TARGET_OS" in
darwin)
	electron=./electron/terminal-browser.app/Contents/MacOS/terminal-browser
	want_exec="./bin/agent-browser ./bin/native-scroll-helper ./bin/terminal-browser"
	;;
linux)
	electron=./electron/pixel
	want_exec="./bin/agent-browser ./bin/terminal-browser ./electron/chrome-sandbox ./electron/chrome_crashpad_handler ./electron/pixel"
	;;
*) echo "error: unsupported TARGET_OS $TARGET_OS" >&2; exit 1 ;;
esac

for want in ./bin/terminal-browser ./bin/agent-browser ./config.yaml \
	./cli/dist/main.js ./licenses/terminal-browser/LICENSE "$electron"; do
	grep -qxF "$want" <<<"$members" || {
		echo "error: $TAR is missing '$want'" >&2
		exit 1
	}
done
if grep -q '^\./skills/' <<<"$members"; then
	echo "error: $TAR still bundles upstream's agent skills" >&2
	exit 1
fi
if grep -q '^\./agent-browser/' <<<"$members"; then
	echo "error: $TAR still ships agent-browser outside bin/" >&2
	exit 1
fi
echo "ok: expected payload present"

# Regular files with any exec bit, in archive order.
execs="$(python3 -c '
import sys, tarfile
for m in tarfile.open(sys.argv[1]):
    if m.isreg() and m.mode & 0o111:
        print(m.name)
' "$TAR")"
last="$(printf '%s\n' "$execs" | tail -1)"
if [ "$last" != ./bin/terminal-browser ]; then
	echo "error: last executable is '$last', want ./bin/terminal-browser" >&2
	exit 1
fi

# On darwin the Electron executable and its helpers must stay executable too.
required_exec() {
	case " $want_exec " in *" $1 "*) return 0 ;; esac
	[ "$TARGET_OS" = darwin ] || return 1
	case "$1" in
	./electron/terminal-browser.app/Contents/MacOS/* | \
		*"/Electron Helper"*.app/Contents/MacOS/* | \
		*/Helpers/chrome_crashpad_handler) return 0 ;;
	esac
	return 1
}
unexpected=""
while read -r f; do
	required_exec "$f" || unexpected="$unexpected$f"$'\n'
done <<<"$execs"
if [ -n "$unexpected" ]; then
	echo "error: unexpected executables would be published onto PATH:" >&2
	printf '%s\n' "$unexpected" >&2
	exit 1
fi
echo "ok: only required executables, launcher last"

# Inspect the packaged files, not the staging tree. These anchors cover both
# removed side effects and their Rune-local replacements.
python3 - "$TAR" <<'PY'
import sys
import tarfile

with tarfile.open(sys.argv[1], "r:gz") as archive:
    cli = archive.extractfile("./cli/dist/main.js").read().decode()
    browser = archive.extractfile("./browser/dist/main.js").read().decode()
    upstream_license = archive.extractfile("./licenses/terminal-browser/LICENSE").read().decode()
    launcher_source = archive.extractfile("./bin/terminal-browser").read().decode()

assert 'pkg install browser' in launcher_source
assert 'ROOT="$RUNE_DATADIR/lib/browser"' in launcher_source
assert 'Zenbu Labs, Inc.' in upstream_license
assert 'ripgrep' not in upstream_license

for forbidden in (
    'if (command !== "setup") ensureSetup();',
    'const sandbox = apparmorSetup(electronBinary());',
    '      apparmorSetup(electron);',
    'import_node_path9.default.join(import_node_os5.default.homedir(), ".terminal-browser", "logs")',
):
    assert forbidden not in cli, f"unexpected CLI side effect: {forbidden}"
assert 'if (command === "setup") fail("setup is disabled in the Rune package");' in cli
assert 'var LOG_DIR = LOGS_DIR;' in cli
# The launcher points `terminal-browser action` at the relocated agent-browser
# through upstream's override, which the CLI checks before DIST_ROOT.
assert 'const override = process.env.TERMINAL_BROWSER_AGENT;' in cli
assert 'export TERMINAL_BROWSER_AGENT="${TERMINAL_BROWSER_AGENT:-$ROOT/bin/agent-browser}"' in launcher_source
assert 'var OUTPUT_ROOT = import_node_path9.default.join(DATA_DIR, "recordings");' in browser
assert 'var OUTPUT_ROOT = "/tmp/recordings";' not in browser

# An unfocused terminal throttles every page the way a hidden tab is, through
# the host's frame rate alone, so focus bookkeeping is untouched.
assert browser.count('      handleTerminalFocus(focused) {\n        this.setActive(this.focused, focused);\n        this.terminalFocused = focused;\n        for (const host of this.hosts())\n          host.setTerminalFocus(focused);\n      }\n') == 1
assert browser.count('        const shown = this.visible && (this.terminalFocused !== false || this.frameBoost !== null);\n        this.window.webContents.setFrameRate(shown || this.framePinned ? (0, frame_rate_1.frameRate)() : 4);\n') == 1
assert browser.count('      setTerminalFocus(focused) {\n') == 1
# Scrolling an unfocused pane lifts the throttle while the wheel is active.
assert browser.count('      frameBoost = null;\n      boostFrameRate() {\n') == 1
assert browser.count('        this.boostFrameRate();\n        this.input.wheel(event);\n') == 1
# A page opened while the terminal is unfocused starts throttled.
assert browser.count('        host.setTerminalFocus(registry2.terminalFocused);\n        host.setVisible(!initial.hidden);\n') == 1
assert browser.count('      focused = null;\n      terminalFocused = true;\n') == 1
assert 'registry2?.handleTerminalFocus(focused);' in browser, "pixel no longer routes terminal focus to the registry"
assert 'this.window.webContents.setFrameRate(this.visible || this.framePinned' not in browser

# Page dialogs: every tab frame gets the main-world overrides, sessions
# register with the bridge for their lifetime, and native dialogs stay off.
assert browser.count('}\n${DIALOG_PRELOAD}`\n') == 1
assert browser.count('  async start() {\n    installDialogBridge(this);\n') == 1
assert browser.count('    this.shuttingDown = true;\n    dialogSessions.delete(this);\n') == 1
assert browser.count('function answerDialog(') == 1
assert 'preload: this.browserPreload' in browser, "tabs no longer load the react-grab preload"
assert 'nodeIntegrationInSubFrames: true' in browser, "pixel no longer runs preloads in subframes"
assert 'disableDialogs: true' in browser

# App links ask through the same bridge; other permission requests keep
# pixel's answers. Local network access is reported as granted, as Electron
# doesn't enforce it.
assert browser.count('      target.setPermissionRequestHandler((contents, permission, callback, details) => {\n        if (permission === "openExternal")\n          return askOpenExternal(contents, details, callback);\n        callback(granted(contents, permission));\n') == 1
assert browser.count('      target.setPermissionCheckHandler((contents, permission) => granted(contents, permission));\n') == 1
assert browser.count('function answerOpenExternal(') == 1
assert browser.count('      "midi",\n      "local-network-access",\n      "local-network",\n      "loopback-network"\n    ]);\n') == 1

# The page fills the pane below the toolbar with no surrounding border.
assert '  const pad = 0;\n  const padLeft = 0;\n  const padBottom = 0;\n' in browser
assert 'Math.round(info.basePx * 0.45)' not in browser
assert 'agentActive ? theme.accent : theme.frame' not in browser

# WebView clipping, agent glow, and both DevTools layers must use the same
# square radius, including when DevTools is docked at the bottom/right.
assert browser.count('function seamRadius(radius, dock, side) {\n  return 0;\n}') == 1
for call, count in (
    ('seamRadius(layout.rem * 0.55, dock, "page")', 0),
    ('seamRadius(Math.max(2, layout.rem * 0.55 - 1), dock, "page")', 2),
    ('seamRadius(layout.rem * 0.55, rect.dock, "devtools")', 1),
    ('seamRadius(Math.max(2, layout.rem * 0.55 - 1), rect.dock, "devtools")', 1),
):
    assert browser.count(call) == count, f"viewport radius call changed: {call}"
PY
echo "ok: patched JS invariants"

# Use a stub executable, so this checks the launcher without starting Electron
# or running a browser command. Keep HOME outside the simulated Rune data dir.
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
tar -xzf "$TAR" -C "$tmp" ./bin/terminal-browser
launcher="$tmp/bin/terminal-browser"
mkdir -p "$tmp/home" "$tmp/rune/lib/browser/electron"
cat > "$tmp/rune/lib/browser/electron/pixel" <<'SH'
#!/bin/sh
printf '%s\n' "$XDG_DATA_HOME" "$XDG_STATE_HOME" "$XDG_CACHE_HOME" \
    "$XDG_CONFIG_HOME" "$XDG_RUNTIME_DIR" "$TMPDIR" \
    "$TERMINAL_BROWSER_INTEROP_DIR" "$TERMINAL_BROWSER_APPDATA" \
    "$TERMINAL_BROWSER_CONFIG_DIR" "$TERMINAL_BROWSER_DIST_ROOT" \
    "$TERMINAL_BROWSER_AGENT" "$PIXEL_FPS" "$1" "$2"
SH
chmod +x "$tmp/rune/lib/browser/electron/pixel"
if (cd "$tmp/home" && env -u RUNE_DATADIR HOME="$tmp/home" "$launcher" --help) >"$tmp/unset.out" 2>&1; then
    echo 'error: launcher accepts unset RUNE_DATADIR' >&2; exit 1
fi
if (cd "$tmp/home" && RUNE_DATADIR=relative HOME="$tmp/home" "$launcher" --help) >"$tmp/relative.out" 2>&1; then
    echo 'error: launcher accepts relative RUNE_DATADIR' >&2; exit 1
fi
HOME="$tmp/home" RUNE_DATADIR="$tmp/rune" "$launcher" --help >"$tmp/actual.out"
runtime="$(sed -n 5p "$tmp/actual.out")"
printf '%s\n' \
    "$tmp/rune/terminal-browser/data" "$tmp/rune/terminal-browser/state" \
    "$tmp/rune/terminal-browser/cache" "$tmp/rune/terminal-browser/config" \
    "$runtime" "$tmp/rune/terminal-browser/tmp" \
    "$tmp/rune/terminal-browser/interop" "$tmp/rune/terminal-browser/appdata" \
    "$tmp/rune/terminal-browser/config/terminal-browser" \
    "$tmp/rune/lib/browser" "$tmp/rune/lib/browser/bin/agent-browser" \
    60 "$tmp/rune/lib/browser/cli/dist/main.js" '--help' >"$tmp/expected.out"
diff -u "$tmp/expected.out" "$tmp/actual.out"
if [ -n "$(ls -A "$tmp/home")" ] || [ -e "$tmp/home/relative" ]; then
    echo 'error: launcher wrote outside RUNE_DATADIR' >&2; exit 1
fi
echo "ok: launcher data directory isolation"

# A caller's own frame rate wins over the launcher's cap.
fps="$(HOME="$tmp/home" RUNE_DATADIR="$tmp/rune" PIXEL_FPS=24 "$launcher" --help | sed -n 12p)"
if [ "$fps" != 24 ]; then
    echo "error: PIXEL_FPS=24 was not passed through, got '$fps'" >&2; exit 1
fi
echo "ok: launcher frame rate cap"

# terminal-browser binds its longest socket at
# <XDG_RUNTIME_DIR>/terminal-browser-<hash>/agent-browser/terminal-browser-<pid>-<seq>.sock;
# sun_path holds 103 bytes on macOS. The data directory used here is longer than
# a typical ~/.rune, so a runtime directory under it would not fit.
sock="$runtime/terminal-browser-00000000/agent-browser/terminal-browser-4194304-999.sock"
if [ "${#sock}" -gt 103 ]; then
    echo "error: socket path is ${#sock} bytes, over the 103-byte limit: $sock" >&2; exit 1
fi
if [ ! -d "$runtime" ] || [ -L "$runtime" ] || [ ! -O "$runtime" ] ||
    [ "$(ls -ld "$runtime" | cut -c1-10)" != drwx------ ]; then
    echo "error: runtime directory $runtime is not private" >&2; exit 1
fi
echo "ok: socket paths fit sun_path"

if [ "$TARGET_OS" = darwin ] && command -v codesign >/dev/null; then
	tar -xzf "$TAR" -C "$tmp" ./electron
	codesign --verify --deep --strict "$tmp/electron/terminal-browser.app"
	echo "ok: macOS app signature verifies"
fi