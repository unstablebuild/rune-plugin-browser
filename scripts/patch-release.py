#!/usr/bin/env python3
"""Adapt the pinned release's setup, writable paths, and viewport for Rune.

Replacements fail closed if the upstream JS bundle changes: bump the pin and
review upstream side effects before updating these anchors.
"""

from pathlib import Path
import sys


def patch(path: Path, replacements: list[tuple[str, str]]) -> None:
    contents = path.read_text()
    for old, new in replacements:
        occurrences = contents.count(old)
        if occurrences != 1:
            sys.exit(f"{path}: expected one occurrence of {old!r}, found {occurrences}")
        contents = contents.replace(old, new, 1)
    path.write_text(contents)


root = Path(sys.argv[1] if len(sys.argv) > 1 else "pkg")
patch(
    root / "cli/dist/main.js",
    [
        # Setup edits other applications' settings and installs agent skills
        # outside Rune's data dir. Both implicit and explicit paths must go.
        ('  if (command !== "setup") ensureSetup();\n', ""),
        (
            '  if (command === "setup") {\n'
            '    const sandbox = apparmorSetup(electronBinary());\n'
            '    linkSkills();\n'
            '    const editors = setupCommand();\n'
            '    markSetupDone();\n'
            '    return editors !== 0 ? editors : sandbox;\n'
            '  }',
            '  if (command === "setup") fail("setup is disabled in the Rune package");',
        ),
        # Do not invoke sudo or install a system-wide AppArmor profile on
        # browser launch; retain upstream's sandbox check and error message.
        (
            '    if (sandboxError) {\n'
            '      apparmorSetup(electron);\n'
            '      sandboxError = linuxSandboxError(electron);\n'
            '    }\n'
            '    if (sandboxError) fail(sandboxError);',
            '    if (sandboxError) fail(sandboxError);',
        ),
        (
            'var LOG_DIR = import_node_path9.default.join(import_node_os5.default.homedir(), ".terminal-browser", "logs");',
            'var LOG_DIR = LOGS_DIR;',
        ),
    ],
)
patch(
    root / "browser/dist/main.js",
    [
        ('var OUTPUT_ROOT = "/tmp/recordings";',
         'var OUTPUT_ROOT = import_node_path9.default.join(DATA_DIR, "recordings");'),
        # Throttle the page like a hidden tab while the terminal is not
        # focused. pixel only throttles tabs its own tab strip hides, and the
        # engine never reports the "visible" event that would tell it about
        # the host's tabs; the terminal's focus report is the one signal Rune
        # drives, and it goes out when the tab is unbound from a window, when
        # another window takes focus, and when Rune's own window loses focus.
        # The frame rate is the only thing touched: the focused view and the
        # page's own focus are left as they are, so input resumes where it
        # left off once focus returns. A recording keeps its pinned rate. The
        # registry remembers the last report for the pages opened while the
        # terminal is unfocused, such as those an agent opens in a tab the
        # user is not looking at.
        (
            '      views = /* @__PURE__ */ new Set();\n'
            '      focused = null;\n',
            '      views = /* @__PURE__ */ new Set();\n'
            '      focused = null;\n'
            '      terminalFocused = true;\n',
        ),
        (
            '      handleTerminalFocus(focused) {\n'
            '        this.setActive(this.focused, focused);\n'
            '      }\n',
            '      handleTerminalFocus(focused) {\n'
            '        this.setActive(this.focused, focused);\n'
            '        this.terminalFocused = focused;\n'
            '        for (const host of this.hosts())\n'
            '          host.setTerminalFocus(focused);\n'
            '      }\n',
        ),
        (
            '      applyFrameRate() {\n'
            '        this.window.webContents.setFrameRate(this.visible || this.framePinned ? (0, frame_rate_1.frameRate)() : 4);\n'
            '      }\n',
            '      applyFrameRate() {\n'
            '        const shown = this.visible && this.terminalFocused !== false;\n'
            '        this.window.webContents.setFrameRate(shown || this.framePinned ? (0, frame_rate_1.frameRate)() : 4);\n'
            '      }\n'
            '      setTerminalFocus(focused) {\n'
            '        if (this.terminalFocused === focused || this.stopped)\n'
            '          return;\n'
            '        this.terminalFocused = focused;\n'
            '        this.applyFrameRate();\n'
            '        if (focused && this.visible)\n'
            '          this.window.webContents.invalidate();\n'
            '      }\n',
        ),
        (
            '        host.setVisible(!initial.hidden);\n'
            '        if (!initial.hidden && (initial.autoFocus ?? registry2.views.size === 1))\n',
            '        host.setTerminalFocus(registry2.terminalFocused);\n'
            '        host.setVisible(!initial.hidden);\n'
            '        if (!initial.hidden && (initial.autoFocus ?? registry2.views.size === 1))\n',
        ),
        # Fill the Rune pane: the page spans the full width and height below
        # the toolbar, with no padding or border line around it. The agent
        # glow still marks agent-controlled tabs.
        (
            '  const pad = Math.round(info.basePx * 0.45);\n'
            '  const padLeft = Math.round(info.basePx * 0.2);\n'
            '  const padBottom = Math.round(info.basePx * 0.2);\n',
            '  const pad = 0;\n'
            '  const padLeft = 0;\n'
            '  const padBottom = 0;\n',
        ),
        (
            '    !coveredByReview && /* @__PURE__ */ (0, import_jsx_runtime9.jsx)(\n'
            '      import_pixel11.Box,\n'
            '      {\n'
            '        style: {\n'
            '          position: "absolute",\n'
            '          inset: { top: layout.page.y - 1, left: layout.page.x - 1 },\n'
            '          width: layout.page.width + 2,\n'
            '          height: layout.page.height + 2,\n'
            '          cornerRadius: seamRadius(layout.rem * 0.55, dock, "page"),\n'
            '          border: { width: 1, color: agentActive ? theme.accent : theme.frame }\n'
            '        }\n'
            '      }\n'
            '    ),\n',
            '',
        ),
        # Square the viewport border, WebView clip, agent glow, and docked
        # DevTools together. Leave buttons, menus, and website styling alone.
        (
            'function seamRadius(radius, dock, side) {\n'
            '  if (!dock) return radius;\n'
            '  if (side === "page") {\n'
            '    return dock === "bottom" ? { topLeft: radius, topRight: radius, bottomLeft: 0, bottomRight: 0 } : { topLeft: radius, bottomLeft: radius, topRight: 0, bottomRight: 0 };\n'
            '  }\n'
            '  return dock === "bottom" ? { bottomLeft: radius, bottomRight: radius, topLeft: 0, topRight: 0 } : { topRight: radius, bottomRight: radius, topLeft: 0, bottomLeft: 0 };\n'
            '}',
            'function seamRadius(radius, dock, side) {\n'
            '  return 0;\n'
            '}',
        ),
    ],
)