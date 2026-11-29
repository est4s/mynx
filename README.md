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
  install it, open it, and you're at a Debian shell, or in a touch
  view of lists to tap, or on a Linux desktop.

> **Status:** early and changing fast; releases are on
> [GitHub](../../releases).

<table>
  <tr>
    <td align="center"><img src="docs/images/menu.png" width="200" alt="Menu"><br>Menu</td>
    <td align="center"><img src="docs/images/agent.png" width="200" alt="AI agent"><br>AI agent</td>
    <td align="center"><img src="docs/images/compass.png" width="200" alt="Compass"><br>Compass</td>
    <td align="center"><img src="docs/images/drive.png" width="200" alt="Drive"><br>Drive</td>
  </tr>
  <tr>
    <td align="center"><img src="docs/images/tuner.png" width="200" alt="Tuner"><br>Tuner</td>
    <td align="center"><img src="docs/images/torch.png" width="200" alt="Torch"><br>Torch</td>
    <td align="center"><img src="docs/images/spectrum.png" width="200" alt="Spectrum"><br>Spectrum</td>
    <td align="center"><img src="docs/images/themes.png" width="200" alt="Themes"><br>Themes</td>
  </tr>
  <tr>
    <td align="center"><img src="docs/images/touch-home.png" width="200" alt="Touch view's Home"><br>Touch view</td>
    <td align="center"><img src="docs/images/touch-chats.png" width="200" alt="Chats with Claude Code"><br>Chats</td>
    <td align="center"><img src="docs/images/touch-chat.png" width="200" alt="A chat with Claude Code"><br>Chat</td>
    <td align="center"><img src="docs/images/touch-files.png" width="200" alt="Files"><br>Files</td>
  </tr>
</table>

## What you get

- **Two ways in:** the **terminal view**, keyboard first, with a
  launcher menu; or the **touch view** (`mynx set view touch`, or the
  menu's Settings → Touch view): Home with your apps, games, agents
  and settings as lists to tap, a file manager to tap (copy, move,
  rename, share, open a terminal or a chat in a folder), and settings
  pages, with the terminal a tap away.
- **Chat with Claude Code** in the touch view: your chats from every
  folder, messages, tool cards and Allow/Deny, several working at
  once, and a card for what it makes (an app to open, a picture, a
  PDF, a page) with Open, View and Share. A chat moves to a
  terminal tab when you'd rather type (`claude --resume`).
- **A Linux desktop:** XFCE and Debian's graphical programs (Firefox
  too) on the phone, through an X server built into the app.
  `mynx desktop install` installs XFCE; then it opens from the menu
  or Home. A finger is a touchpad (or taps directly), the clipboard
  is shared both ways, sound works, and the ⋮ menu restarts or shuts
  it down without leaving it. If it stops by itself, it starts again.
- **Another phone as a screen:** pair a second phone running mynx
  over Wi-Fi with a code (the link is encrypted), and send it an
  app, a terminal tab or part of the desktop: its own monitor, or
  half of one wide screen across both phones. Everything runs on the
  first phone; the second shows it and sends its touches back.
- **Apps in HTML and JavaScript:** a folder in `~/apps` with an
  `index.html` opens on a screen of its own, with no build and no
  install, and reloads by itself when its files change. It sees only
  its own folder. An app can also be served by a background service
  on `127.0.0.1`, started when the app opens. Pages reach the phone
  through `mynx.js`: location, sensors, camera, microphone, vibration,
  Bluetooth LE and serial ports, each private one asked once per app.
  Apps can go full screen and get their own home screen shortcut. Try
  the `sketch` and `gadgets` examples, or ask an agent to make one.
- **Android apps, built on the phone:** `mynx android-sdk install`
  sets up what an agent needs to build an APK in Debian, and `mynx
  install-apk` opens Android's installer for it.
- **Example terminal apps to start from:** a compass, a spirit level, a
  flashlight, a sound spectrum, a sound meter, a guitar tuner and a
  metronome, each a short Python program that uses the phone. Run
  them, read them, or copy one into `~/terminal-apps` and make it your
  own: it shows up in the menu under Apps → Terminal apps, and can
  have its own key bar.
- **Built for AI agents:** one-tap install of Claude Code, Codex or
  Gemini CLI (official installers, your own account), a guide that
  ships with the app (`/opt/mynx/AGENTS.md`, pointed to from
  `~/AGENTS.md`) so they can change your setup and use the phone for
  you, and a phone notification when they finish or need you.
- **The phone from the shell:** notifications, clipboard, share,
  camera and flashlight, location, sensors, battery, vibration
  (effects and patterns), and sound, so Linux programs play through
  the speaker and record from the microphone.
- **Development boards:** plug an Arduino, an ESP32 or a USB-serial
  adapter into a USB-C OTG cable and it becomes a serial port in
  Debian (`/dev/ttyUSB0`, `rfc2217://localhost:2217`), so `esptool`,
  `avrdude`, `arduino-cli`, PlatformIO, `mpremote` and `picocom` find
  it, flash it, reset it into its bootloader and talk to it. A serial
  monitor (`mynx usb monitor`) comes with its own key bar. CH340,
  CP210x, FTDI, PL2303 and native USB (CDC ACM). Tools that drive a
  device themselves over USB work too: `picotool` flashes a Raspberry
  Pi Pico, and `lsusb`, pyusb and other libusb tools find and open
  devices. `mynx uf2 flash` puts a UF2 file on a board's bootloader
  drive, which Android won't mount. Bluetooth serial (SPP): a paired
  ESP32 or HC-05 becomes a port too (`mynx bt bind`, `/dev/rfcomm0`).
  Bluetooth LE: `mynx ble` scans, reads, writes and subscribes to
  a device's characteristics, and a Nordic UART or HM-10 device
  becomes a serial port too (`mynx ble bind`, `/dev/serial/nus0`).
- **Debian 13 (arm64).** `apt install` whatever you need; your files
  and packages survive app updates. The phone's storage is at
  `/storage/emulated/0`, all of it once you allow it (`mynx storage
  allow`).
- **Tabs** that keep running in the background and come back when you
  reopen the app. Swipe sideways to switch.
- **Background services** for servers and daemons (a web server,
  `sshd`, a bot), since there's no systemd: each runs in a hidden
  terminal, restarts when it fails, can start with the app, and opens
  as a tab when you want to see it. Define them in
  `~/.config/mynx/services.conf` or with `mynx service add`.
- **A key bar** above the phone's keyboard (Esc, Tab, Ctrl, arrows, …)
  that changes with what's running: the file manager, games, AI agents
  and your own programs can each have their own. A bar can make the
  volume keys send keys too.
- **Viewers for your files:** text and source code (highlighted, with
  an editor), Markdown, PDF, HTML pages, audio and video open in
  mynx's own viewers,
  from the terminal (`mynx open FILE`) or a file manager; audio keeps
  playing in the background. Or pick another app per kind.
- **A ready setup:** a launcher menu, a file manager
  ([nnn](https://github.com/jarun/nnn)), ten themes, a Nerd Font, the
  starship prompt and a few terminal games. Every setting is a text
  file in `~/.config/mynx/`, with an editor for each and undo.

## Install

Needs an **arm64** phone with **Android 8** or newer.

1. Download `mynx-X.Y.Z.apk` from [Releases](../../releases).
2. Open it. The first time, Android asks you to allow installing apps
   from your browser or Files app.
3. Open mynx. The first launch unpacks Debian, which takes a minute or
   two; after that it opens straight into the menu.

mynx checks for a new version once a day and tells you; `mynx update`
installs it, keeping Debian and your files. Afterwards it shows what's
new; `mynx notes` has the notes of every release.

## Getting started

- The **menu** opens first: apps, games, AI agents, settings. `menu`
  brings it back from the shell. Prefer tapping? Settings → Touch
  view.
- **Linux desktop** in the menu (or Home) offers to install XFCE the
  first time, then opens it. Back returns to where you were; it keeps
  running until you shut it down.
- **AI agents** in the menu installs and starts Claude Code, Codex or
  Gemini CLI; sign in with your own account. How well each works
  here:
  - **Claude Code:** works, tested.
  - **Codex:** works, tested, with its sandbox turned off. Its sandbox
    can't run under proot, so mynx asks to turn it off when it
    installs Codex.
  - **Gemini CLI:** not tested yet.
- `apt update`, then `apt install` any Debian package.
- `mynx edit` (the menu's Settings → App settings) changes the theme, font and key
  bars; `mynx help` lists everything the `mynx` command does.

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

`mynx report "what went wrong"` (or the menu's Settings → Help → Report a
bug)
shows a report with your phone's details, and sends it as a GitHub
issue only once you agree. You can also open an
[issue](../../issues) yourself.

`mynx github` (the main menu's "Set up GitHub" until it's done, then
Settings → System → GitHub setup) installs `git` and `gh`, signs
you in to GitHub in the browser and sets git's name and email; then
bug reports go straight to GitHub.

## License

mynx is free software under the **MIT License**: see
[`LICENSE`](LICENSE). If you distribute a changed version, please give
it its own name and icon. The components it bundles keep their own
licences; `mynx about` lists them with their sources.

Want to help build it? See [`docs/ROADMAP.md`](docs/ROADMAP.md).
