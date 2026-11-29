<h1 align="center"><img src="docs/images/mynx.svg" width="440" alt="mynx"></h1>

**Your phone, your tools.** mynx is a new way to use a smartphone:
instead of searching an app store for something close enough and
putting up with its ads, tracking and subscriptions, you make the tool
you want, the way you want it. Describe it to an AI agent, or write it
yourself, and it runs right there on your phone, with its camera,
sensors, microphone, speaker and flashlight.

- **No ads, no tracking, no accounts.** mynx collects nothing
  ([`PRIVACY.md`](PRIVACY.md)), and it's free and open source.
- **Yours to change.** Every app it ships is a short program you can
  read and copy, and every setting is a text file. Change anything, or
  ask an agent to.
- **Debian Linux built in.** No root, no Termux, no setup scripts:
  install it, open it, and ask for what you want. A Debian shell and
  a Linux desktop are a tap away.

> **Status:** early and changing fast; releases are on
> [GitHub](../../releases).

<table>
  <tr>
    <td align="center"><img src="docs/images/touch-home.png" width="160" alt="Home"><br>Home</td>
    <td align="center"><img src="docs/images/touch-drawer.png" width="160" alt="The drawer: chats, apps, games, settings"><br>Drawer</td>
    <td align="center"><img src="docs/images/touch-chat.png" width="160" alt="A chat with Claude Code"><br>Chat</td>
    <td align="center"><img src="docs/images/touch-files.png" width="160" alt="Files"><br>Files</td>
    <td align="center"><img src="docs/images/desktop.png" width="160" alt="The Linux desktop, XFCE"><br>Linux desktop</td>
  </tr>
</table>

One desktop across two phones, a window spanning both (another
phone as a screen, `span`):

<table>
  <tr>
    <td align="center"><img src="docs/images/screen-a.png" width="160" alt="The left half of the desktop, a CAD program's window on it, on the first phone"><br>This phone</td>
    <td align="center"><img src="docs/images/screen-b.jpg" width="160" alt="The same window's right half, on a second phone"><br>The other phone</td>
  </tr>
</table>

In the terminal view, for the keyboard:

<table>
  <tr>
    <td align="center"><img src="docs/images/menu.png" width="160" alt="The launcher menu"><br>Menu</td>
    <td align="center"><img src="docs/images/agent.png" width="160" alt="An AI agent in a terminal tab"><br>AI agent</td>
    <td align="center"><img src="docs/images/compass.png" width="160" alt="The compass terminal app"><br>Compass</td>
    <td align="center"><img src="docs/images/tuner.png" width="160" alt="The tuner terminal app"><br>Tuner</td>
  </tr>
</table>

## What you get

- **Touch view** (the default): ask Claude Code for what you want,
  follow its work in a chat (Allow/Deny, cards for what it makes),
  and tap through your files, apps and settings.
- **Terminal view**, keyboard first: tabs, a launcher menu, key bars,
  themes and a file manager (nnn). Switch views in Settings.
- **AI agents:** Claude Code, Codex or Gemini CLI, installed with
  one tap, signed in with your own account, and told by a guide that
  ships with the app how to change your setup and use the phone.
- **Apps you make:** web apps in HTML and JavaScript that reach the
  phone through `mynx.js`, terminal apps in Python, even Android
  APKs, built right on the phone.
- **The phone from Debian:** camera, flashlight, location, sensors,
  microphone and speaker, notifications, clipboard and sharing.
- **A Linux desktop:** XFCE and Debian's graphical programs, Firefox
  too, on an X server built into the app.
- **Another phone as a screen:** send it an app, a terminal tab or
  half of the desktop over Wi-Fi.
- **Development boards:** Arduino, ESP32, Pico and more over USB or
  Bluetooth, as serial ports that esptool, PlatformIO and
  arduino-cli find.
- **Debian 13 (arm64)** with `apt`, background services, and viewers
  for text, code, Markdown, PDF, audio and video. Your files and
  packages survive app updates.

`/opt/mynx/AGENTS.md` and `/opt/mynx/docs/` (in the app, and in
[`tools/`](tools/AGENTS.md) here) explain all of it in detail.

## Install

Needs an **arm64** phone with **Android 8** or newer.

1. Download `mynx-X.Y.Z.apk` from [Releases](../../releases).
2. Open it. The first time, Android asks you to allow installing apps
   from your browser or Files app.
3. Open mynx. The first launch unpacks Debian, which takes a minute or
   two; after that it opens straight on Home.

mynx checks for a new version once a day and tells you; `mynx update`
installs it, keeping Debian and your files. Afterwards it shows what's
new; `mynx notes` has the notes of every release.

## Getting started

- mynx opens on **Home**: type what you want to make. The first time,
  it offers to install Claude Code; sign in with your own account.
- **☰** has your chats, apps, games, services and settings;
  **Terminal** at its bottom opens a shell. Prefer the keyboard?
  Settings → Appearance → View → Terminal, or `mynx set view
  terminal`.
- **Linux desktop** (☰, under Linux) offers to install XFCE the first
  time, then opens it. Back returns to where you were; it keeps
  running until you shut it down.
- **Other agents:** Codex works, with its sandbox turned off (it
  can't run under proot, so mynx asks when it installs Codex); Gemini
  CLI isn't tested yet. They run in a terminal tab.
- `apt update`, then `apt install` any Debian package; `mynx help`
  lists everything the `mynx` command does.

## Good to know

- Debian runs through `proot`, not a virtual machine: no `systemd`,
  Docker or kernel modules, and heavy builds are slower than on a PC.
- Android 12 and later kill big builds (a parallel compile):
  `/opt/mynx/AGENTS.md` ("How it runs") says how to turn that limit
  off.
- Another phone as a screen needs both phones on the same Wi-Fi (or
  one's hotspot), and mynx on both.
- Long jobs in a tab can pause while the screen is off. Background
  services keep the CPU awake by themselves (`wakelock = auto`, the
  default); `mynx set wakelock on` does it whenever the app runs, at
  some cost in battery.

## Help and bug reports

`mynx report "what went wrong"` (or Settings → Help → Report a bug)
shows a report with your phone's details, and sends it as a GitHub
issue only once you agree. You can also open an
[issue](../../issues) yourself.

`mynx github` ("Set up GitHub" in the menu until it's done, then
Settings → System → GitHub setup) installs `git` and `gh`, signs
you in to GitHub in the browser and sets git's name and email; then
bug reports go straight to GitHub.

## License

mynx is free software under the **MIT License**: see
[`LICENSE`](LICENSE). If you distribute a changed version, please give
it its own name and icon. The components it bundles keep their own
licences; `mynx about` lists them with their sources.

Want to help build it? See [`docs/ROADMAP.md`](docs/ROADMAP.md).
