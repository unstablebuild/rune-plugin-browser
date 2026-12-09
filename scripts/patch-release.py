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

# A page's alert, confirm and prompt open as Rune prompts. Electron has no
# main-process hook for them, and dialogs stay disabled on the page windows,
# so the tab preload replaces the three functions in the page's main world
# with ones that block on a synchronous IPC, as a native dialog does. The main
# process asks through `runectl wm prompt` with the environment of the
# terminal that opened the session, so the prompt opens in that workspace. The
# runectl is the one the package's requirement installs in Rune's data
# directory. Stopping runectl closes the prompt, which happens when the page
# goes away or navigates. Prompts in a workspace open one at a time, since Rune
# keeps one prompt per message. Page text is escaped, so it can't render as
# markdown (links, images), and is introduced by the page's host. From a
# page's second dialog on, "Block dialogs" silences it until it navigates.
# Anything that goes wrong, such as a Rune that can't serve prompt fields,
# answers like a disabled dialog: alert returns, confirm is false, prompt is
# null. Tabs an agent is driving keep those answers, since an agent can't
# answer a Rune prompt.
# Links that open another app (custom schemes such as mailto: or an app's own
# scheme) reach the session's permission request handler as openExternal,
# which pixel denies; they ask the same way, with the app's name, and open it
# only on "Open". While one is asked, the page's other app links are denied,
# and from its second on, "Block app links" denies them until it navigates.
DIALOG_BRIDGE = r'''
var tbDialogElectron = require("electron");
var tbDialogChildProcess = require("node:child_process");
var tbDialogPath = require("node:path");
var DIALOG_CHANNEL = "terminal-browser:dialog";
var DIALOG_TEXT_LIMIT = 2e3;
var DIALOG_BLOCK = "Block dialogs";
var OPEN_EXTERNAL_BLOCK = "Block app links";
var dialogSessions = /* @__PURE__ */ new Set();
var dialogPages = /* @__PURE__ */ new Map();
var dialogQueues = /* @__PURE__ */ new Map();
var dialogChildren = /* @__PURE__ */ new Set();
var dialogBridgeInstalled = false;
function dialogMainWorld(ask) {
  const { setTimeout: later, clearTimeout: cancelLater } = window;
  let unloading = false;
  let beforeUnload = null;
  window.addEventListener("beforeunload", () => {
    cancelLater(beforeUnload);
    beforeUnload = later(() => {
      beforeUnload = null;
    });
  }, true);
  window.addEventListener("pagehide", () => {
    unloading = true;
  }, true);
  window.addEventListener("pageshow", () => {
    unloading = false;
  }, true);
  const silenced = () => unloading || beforeUnload !== null;
  const text = (value) => value === void 0 ? "" : String(value);
  const dialogs = {
    alert() {
      const message = arguments.length ? String(arguments[0]) : "";
      if (!silenced()) ask({ type: "alert", message });
    },
    confirm() {
      const message = text(arguments[0]);
      return !silenced() && ask({ type: "confirm", message }) === true;
    },
    prompt() {
      const message = text(arguments[0]);
      const value = text(arguments[1]);
      if (silenced()) return null;
      const answer = ask({ type: "prompt", message, value });
      return typeof answer === "string" ? answer : null;
    }
  };
  for (const name of Object.keys(dialogs)) {
    Object.defineProperty(window, name, { value: dialogs[name], writable: true, enumerable: true, configurable: true });
  }
}
var DIALOG_PRELOAD = `{
  const { contextBridge, ipcRenderer } = require("electron");
  contextBridge.executeInMainWorld({
    func: ${dialogMainWorld.toString()},
    args: [(request) => ipcRenderer.sendSync(${JSON.stringify(DIALOG_CHANNEL)}, request)]
  });
}
`;
function installDialogBridge(session) {
  dialogSessions.add(session);
  if (dialogBridgeInstalled) return;
  dialogBridgeInstalled = true;
  tbDialogElectron.ipcMain.on(DIALOG_CHANNEL, (event, request) => {
    const fallback = request?.type === "confirm" ? false : null;
    answerDialog(event, request, fallback).catch(() => fallback).then((value) => {
      try {
        event.returnValue = value;
      } catch {
      }
    });
  });
  process.once("exit", () => {
    for (const child of dialogChildren) child.kill();
  });
}
function dialogOwner(contents) {
  for (const session of dialogSessions) {
    const tab = session.tabs.findByContents(contents.id);
    if (tab) return { session, tab };
  }
  return null;
}
function dialogPage(contents) {
  let page = dialogPages.get(contents.id);
  if (page) return page;
  page = { shown: 0, blocked: false, appShown: 0, appBlocked: false, appAsking: false };
  dialogPages.set(contents.id, page);
  contents.on("did-navigate", () => {
    page.shown = 0;
    page.blocked = false;
    page.appShown = 0;
    page.appBlocked = false;
  });
  contents.once("destroyed", () => dialogPages.delete(contents.id));
  return page;
}
async function answerDialog(event, request, fallback) {
  const type = request?.type;
  if (type !== "alert" && type !== "confirm" && type !== "prompt") return fallback;
  const contents = event.sender;
  const frame = event.senderFrame;
  const owner = dialogOwner(contents);
  if (!frame || !owner || owner.tab.agentControlAt != null) return fallback;
  const env = owner.session.ctx.env;
  const page = dialogPage(contents);
  if (!env?.RUNE_SOCKET || !env.RUNE_DATADIR || page.blocked) return fallback;
  const message = dialogMessage(frame, typeof request.message === "string" ? request.message : "");
  const value = typeof request.value === "string" ? request.value.replace(/[\r\n]+/g, "") : "";
  return enqueueDialog(env.RUNE_SOCKET, async () => {
    if (contents.isDestroyed() || page.blocked) return fallback;
    const options = type === "alert" ? ["OK"] : ["OK", "Cancel"];
    if (page.shown++ > 0) options.push(DIALOG_BLOCK);
    const args = ["wm", "prompt", "--format=json", "--max-width=60"];
    if (type === "prompt") args.push(`--field=Answer=${value}`);
    args.push("--", message, ...options);
    const answer = await runDialog(contents, env, args);
    if (answer?.Option === DIALOG_BLOCK) page.blocked = true;
    if (answer?.Option !== "OK") return fallback;
    if (type === "confirm") return true;
    if (type === "prompt") return typeof answer.Answers?.[0] === "string" ? answer.Answers[0] : fallback;
    return null;
  });
}
function dialogMessage(frame, text) {
  let host = "";
  try {
    host = new URL(frame.origin).host;
  } catch {
  }
  const site = host ? `**${markdownEscape(host)}**` : "";
  const source = frame.parent ? site ? `An embedded page at ${site}` : "An embedded page on this page" : site || "This page";
  const body = text.length > DIALOG_TEXT_LIMIT ? `${text.slice(0, DIALOG_TEXT_LIMIT)}\u2026` : text;
  const paragraphs = body.split(/\r\n?|\n/).map((line) => markdownEscape(line.replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, "")).replace(/^[ \t]+/, (indent) => "\u00a0".repeat(indent.length))).filter((line) => line.trim());
  return [`${source} says`, ...paragraphs].join("\n\n");
}
function markdownEscape(text) {
  return text.replace(/[!-\/:-@\[-`{-~]/g, "\\$&");
}
function askOpenExternal(contents, details, callback) {
  answerOpenExternal(contents, details ?? {}).catch(() => false).then((open) => callback(open === true));
}
async function answerOpenExternal(contents, details) {
  const owner = contents ? dialogOwner(contents) : null;
  if (!owner || owner.tab.agentControlAt != null) return false;
  const env = owner.session.ctx.env;
  if (!env?.RUNE_SOCKET || !env.RUNE_DATADIR) return false;
  const url = typeof details.externalURL === "string" ? details.externalURL : "";
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(url)?.[1];
  if (!scheme) return false;
  const page = dialogPage(contents);
  if (page.appBlocked || page.appAsking) return false;
  page.appAsking = true;
  try {
    return await enqueueDialog(env.RUNE_SOCKET, async () => {
      if (contents.isDestroyed() || page.appBlocked) return false;
      const options = ["Open", "Cancel"];
      if (page.appShown++ > 0) options.push(OPEN_EXTERNAL_BLOCK);
      const message = openExternalMessage(details.requestingUrl, url, scheme);
      const answer = await runDialog(contents, env, ["wm", "prompt", "--format=json", "--max-width=60", "--", message, ...options]);
      if (answer?.Option === OPEN_EXTERNAL_BLOCK) page.appBlocked = true;
      return answer?.Option === "Open";
    });
  } finally {
    page.appAsking = false;
  }
}
function openExternalMessage(requestingUrl, url, scheme) {
  let host = "";
  try {
    host = new URL(requestingUrl).host;
  } catch {
  }
  let app = "";
  try {
    app = tbDialogElectron.app.getApplicationNameForProtocol(url);
  } catch {
  }
  const site = host ? `**${markdownEscape(host)}**` : "This page";
  const target = app ? `**${markdownEscape(app)}**` : `a **${markdownEscape(scheme)}:** link`;
  return `${site} wants to open ${target}`;
}
function enqueueDialog(key, run) {
  const turn = (dialogQueues.get(key) ?? Promise.resolve()).then(run);
  const done = turn.catch(() => {
  });
  dialogQueues.set(key, done);
  done.then(() => {
    if (dialogQueues.get(key) === done) dialogQueues.delete(key);
  });
  return turn;
}
function runDialog(contents, env, args) {
  return new Promise((resolve) => {
    let child;
    try {
      const runectl = tbDialogPath.join(env.RUNE_DATADIR, "bin", "runectl");
      child = tbDialogChildProcess.spawn(runectl, args, { env, stdio: ["ignore", "pipe", "ignore"] });
    } catch {
      resolve(null);
      return;
    }
    dialogChildren.add(child);
    let output = "";
    const cancel = () => child.kill();
    const onNavigation = (details) => {
      if (details.isMainFrame && !details.isSameDocument) cancel();
    };
    contents.on("destroyed", cancel);
    contents.on("render-process-gone", cancel);
    contents.on("did-start-navigation", onNavigation);
    const finish = () => {
      if (!dialogChildren.delete(child)) return;
      contents.removeListener("destroyed", cancel);
      contents.removeListener("render-process-gone", cancel);
      contents.removeListener("did-start-navigation", onNavigation);
      resolve(dialogAnswer(output));
    };
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      output += chunk;
    });
    child.once("error", finish);
    child.once("close", finish);
  });
}
function dialogAnswer(output) {
  try {
    const answer = JSON.parse(output.trim().split("\n").pop());
    return answer?.success === true ? answer : null;
  } catch {
    return null;
  }
}
'''

patch(
    root / "browser/dist/main.js",
    [
        ('var OUTPUT_ROOT = "/tmp/recordings";',
         'var OUTPUT_ROOT = import_node_path9.default.join(DATA_DIR, "recordings");'),
        # Page dialogs, see DIALOG_BRIDGE. The tab preload runs in every frame
        # (pixel sets nodeIntegrationInSubFrames); its react-grab half stays
        # in the main frame.
        (
            '// browser/src/session/session.tsx\n'
            'var import_jsx_runtime10 = __toESM(require_jsx_runtime());\n',
            '// browser/src/session/session.tsx\n'
            'var import_jsx_runtime10 = __toESM(require_jsx_runtime());\n'
            + DIALOG_BRIDGE,
        ),
        (
            '  void webFrame.executeJavaScript(${JSON.stringify(early)});${copyOnSelectInjection}\n'
            '}\n'
            '`\n',
            '  void webFrame.executeJavaScript(${JSON.stringify(early)});${copyOnSelectInjection}\n'
            '}\n'
            '${DIALOG_PRELOAD}`\n',
        ),
        (
            '  async start() {\n'
            '    if (process.platform === "darwin") import_electron3.app.dock?.hide();\n',
            '  async start() {\n'
            '    installDialogBridge(this);\n'
            '    if (process.platform === "darwin") import_electron3.app.dock?.hide();\n',
        ),
        (
            '    if (this.shuttingDown) return;\n'
            '    this.shuttingDown = true;\n',
            '    if (this.shuttingDown) return;\n'
            '    this.shuttingDown = true;\n'
            '    dialogSessions.delete(this);\n',
        ),
        # App links, see DIALOG_BRIDGE.
        (
            '      target.setPermissionRequestHandler((contents, permission, callback) => {\n'
            '        callback(granted(contents, permission));\n'
            '      });\n',
            '      target.setPermissionRequestHandler((contents, permission, callback, details) => {\n'
            '        if (permission === "openExternal")\n'
            '          return askOpenExternal(contents, details, callback);\n'
            '        callback(granted(contents, permission));\n'
            '      });\n',
        ),
        # Report local network access as granted, which it is: Electron turns
        # off Chromium's Local Network Access checks, so pages already reach
        # localhost and the LAN. pixel's check handler denies everything off
        # its list, so navigator.permissions.query answered "denied", and
        # sites such as Okta FastPass refuse to talk to their local app. A
        # check handler answers only yes or no, and Chromium consults nothing
        # else, so this can't ask. Re-check on bumps: if Electron enables the
        # checks, this grants them to every page.
        (
            '      "clipboard-sanitized-write",\n'
            '      "midi"\n'
            '    ]);\n',
            '      "clipboard-sanitized-write",\n'
            '      "midi",\n'
            '      "local-network-access",\n'
            '      "local-network",\n'
            '      "loopback-network"\n'
            '    ]);\n',
        ),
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
        # Rune still forwards the wheel to an unfocused pane, so scrolling one
        # lifts the throttle until a second after the last wheel event, long
        # enough to cover trackpad momentum and Chromium's smooth scrolling.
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
            '        const shown = this.visible && (this.terminalFocused !== false || this.frameBoost !== null);\n'
            '        this.window.webContents.setFrameRate(shown || this.framePinned ? (0, frame_rate_1.frameRate)() : 4);\n'
            '      }\n'
            '      frameBoost = null;\n'
            '      boostFrameRate() {\n'
            '        if (this.terminalFocused !== false)\n'
            '          return;\n'
            '        const boosted = this.frameBoost !== null;\n'
            '        clearTimeout(this.frameBoost);\n'
            '        this.frameBoost = setTimeout(() => {\n'
            '          this.frameBoost = null;\n'
            '          if (!this.stopped)\n'
            '            this.applyFrameRate();\n'
            '        }, 1e3);\n'
            '        if (!boosted)\n'
            '          this.applyFrameRate();\n'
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
            '      wheel(event) {\n'
            '        if (this.stopped)\n'
            '          return;\n'
            '        this.input.wheel(event);\n'
            '      }\n',
            '      wheel(event) {\n'
            '        if (this.stopped)\n'
            '          return;\n'
            '        this.boostFrameRate();\n'
            '        this.input.wheel(event);\n'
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