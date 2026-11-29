# mynx roadmap

What's planned. The [README](../README.md) describes what ships today;
the work log (`docs/WORKLOG.md`) has the current status and next steps.

**Done:** Debian through proot, tabs, the default setup (theme, font,
launcher menu, games), the file manager and key bars, customization
(`mynx`, the editors, undo), agent support, Android integration,
polish (first run, icon, updates from GitHub Releases), background
services, development boards (USB serial, raw USB, UF2), Bluetooth
(serial, BLE, BLE UART ports), web apps, and touch mode's Home and
Chat for Claude Code (with artifact cards and the hand-off to a tab),
and viewers for text, code, Markdown, audio, video, PDF and HTML,
with a turn's changes as diffs in chat, building Android apps
(`mynx android-sdk`), desktop mode (XFCE on a built-in Termux:X11,
starting again by itself), and the extended screen (a second phone
showing apps, terminal tabs and the desktop).

---

## Planned

### File manager
- nnn in the terminal: open other files in an Android app, share.

### Agent widget
A home screen widget that starts a chat with an AI agent, even when
the app isn't running. Widgets can't hold a text field, so like
Claude's widget it's a set of shortcuts: a bar that looks like a
prompt line ("Ask Claude…") with a mic button at its end.
- **The text box** opens a new tab with the default agent (`mynx
  agent start`, which offers to install it if it's missing). It's an
  intent action like the Settings shortcut's, so `tabToOpen` already
  covers a cold start and a first run that installs Debian.
- **The mic** does the same, then listens with Android's speech
  recognizer (a "Listening…" overlay) and types what was said into
  the agent's prompt without pressing Enter, for every agent.
  Claude Code's own `/voice` is hold-to-talk and Claude-only.
- New settings: `default-agent` (`claude`, `codex`, `gemini`), and
  perhaps `agent-model`, passed as `--model`.
- The widget takes the theme's colours; mynx dev (`.dev`) gets its own
  copy, like the shortcuts.
- To check: whether each agent keeps what's typed while it starts.

### Touch mode
- **Other agents in Chat:** Codex (its `app-server`) and Gemini (ACP),
  with the same artifact cards and "Open in terminal" hand-off
  (`codex resume` and the others' equivalents).
- **Later, not decided** (discussed 2026-11-11): a
  "run, open or ask" box (open an app, run a command in a tab, or
  ask the agent); a launcher mode (mynx as Android's home app, off by
  default, with Android's apps beside Debian's); themes that change
  the launcher too (wallpaper, a bar, terminal panels).
- The agent widget could open straight into a chat.

### Desktop mode
- If Termux:X11 stops working for us, a VNC server in Debian and a
  viewer of our own may be the fallback; not decided.
- An external display with a keyboard and mouse (Android's desktop
  windowing) isn't planned for now (maintainer's decision,
  2026-11-28).

### Extended screen
A second phone running mynx as a screen of the first: pairing,
apps and terminal tabs sent to it, and the desktop across both are
done. Left for later:
- The screen linking again by itself (after a drop, at the app's
  start).
- The bridge (`mynx.js`) in an app sent to the screen.
- Chats, Files and the viewers sent to the screen (the chat hub
  shows one chat at a time: it needs a second one shown).
- Typing with the screen's own keyboard into apps (into terminals it
  works already, through its key bar and a hardware keyboard).
  Later maybe half a keyboard on each phone.

### More of the phone
Further `mynx` commands for the phone's hardware, through Android's
APIs like `mynx sensor` and `mynx camera`, each with `--json` and an
`android-*` setting where it needs a permission.
- **Screen:** keep it on while a program runs (owned by that process,
  like `mynx rotation lock`), and the app's own brightness. The
  phone's brightness needs Android's "modify system settings", which
  the user turns on by hand.
- **Biometric confirm:** a fingerprint or face prompt that answers yes
  or no, for scripts to guard an action (the app must be on screen).
- **Hardware keystore:** keys made in Android's keystore that never
  leave the phone. First use: an `ssh-agent` in Debian that signs with
  them.
- **NFC:** read and write tags (NDEF, and raw ISO-DEP), only while the
  app is on screen; later, the phone as an NFC card (host card
  emulation).
- **Wi-Fi:** the connection (network name, signal, speed, frequency)
  and scans for networks. Scans need the location permission, and
  Android allows about four every two minutes. No monitor mode.
- **Cellular:** signal and network type, send and read SMS, start a
  call. Google Play only allows the SMS and call permissions for a
  phone's default SMS or phone app, so those stay out of a Play build.
- **Video:** record to a file (`mynx camera --video`), with exposure
  and focus settings for photos too. Later, a live stream into Debian
  over a local socket or HTTP (MJPEG), since there's no `/dev/video0`
  without kernel modules.

### Development boards
- **Raw USB hotplug:** devices coming and going while a tool runs
  (libudev's monitor wants libudev-format messages from uid 0, a
  netlink address).

---

## How it works

| Part | Approach |
|---|---|
| App | Kotlin, a single native Android app |
| Terminal | Termux's `terminal-emulator` / `terminal-view` libraries (Apache 2.0) |
| Linux | Termux's Android-patched `proot`, shipped as a native library so it can run on modern Android |
| Debian | A prebuilt arm64 rootfs, customized at build time and unpacked on first launch |
| Builds | GitHub Actions builds and signs the APK |

### Limitations
Because Debian runs through `proot` rather than a virtual machine:
- no `systemd`, Docker or kernel modules
- heavy work (big builds, package installs) is slower than on a PC
- arm64 devices only
