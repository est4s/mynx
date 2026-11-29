"""The `mynx` command. `mynx help` lists the commands."""
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

from . import agents, androidsdk, links, notes, ports, uf2
from .client import TOOLS, Failure, read, record, request, tools_version

HELP = """\
usage: mynx COMMAND [ARGS] [--json]

Commands:
  check        apply config changes now and list problems in them
  settings     list the settings: font size, font, cursor
  get          get KEY: one setting's value
  set          set KEY VALUE: change a setting (applies at once)
  reset        reset KEY|all: settings back to their defaults
  theme        theme [list] | show NAME | set NAME | reset: colour themes
  keybar       keybar [list] | show NAME | edit NAME | reset NAME
  menu         menu [show] | edit | reset: the launcher menu's items
  undo         undo [--list]: take back the last config change
  edit         edit [settings|theme|keybars|menu]: the settings editors
  notify       notify [--if-away] TITLE [TEXT]: a phone notification
  agent        agent [list] | install [NAME] | notify NAME on|off: AI agents
  open         open URL | FILE [--with mynx|android] [--edit]: a link in the browser, a file in its viewer
  vibrate      vibrate [MS] [--strength PCT] | effect NAME | wave STEP... [--repeat] | chain PRIM... | list | stop
  clipboard    clipboard get | set [TEXT]: the phone's clipboard
  share        share FILE... | --text [TEXT]: send to another app
  location     location [--gps] [--stream]: where the phone is
  sensor       sensor list | NAME [--stream]: the phone's sensors
  battery      battery [--stream [--every SECONDS]]: charge, health, power
  camera       camera FILE [--quick front|back]: take a photo
  torch        torch on [PERCENT] | off: the flashlight
  rotation     rotation [status] | lock [portrait|landscape] | unlock
  storage      storage [status] | allow: let Debian see all of the phone's storage
  audio        audio play FILE | record FILE [--seconds N]: sound
  sound        sound [status] | start | install: the sound device
  desktop      desktop [status] | open | start | stop: desktop mode's X server and desktop (XFCE)
  screen       screen [status] | pair [CODE [ADDRESS]] | connect | disconnect | unpair NAME | place SIDE | send app NAME | send tab [N|new] | take [ID] | align: another phone as a screen
  usb          usb [list] | allow [DEVICE] | url|path [PORT] | monitor [PORT]: USB devices and serial ports
  bt           bt [list] | bind DEVICE [PORT] | unbind PORT|DEVICE | settings: Bluetooth serial ports
  ble          ble scan | services DEVICE | read|write|notify DEVICE CHAR | connect DEVICE | bind DEVICE [nusN] | unbind PORT|DEVICE: Bluetooth LE devices
  uf2          uf2 [list] | flash FILE [DEVICE]: flash a board's UF2 bootloader drive
  install-apk  install-apk FILE: open Android's installer for an APK (an app built here)
  android-sdk  android-sdk [status] | install [--yes]: the tools and files for building Android apps here
  fix-links    fix-links DIR...: repair what moving a folder did to its hard links
  app          app [list] | open|reload|shortcut NAME | log NAME [-n N]
               | permissions [NAME [PERMISSION allow|deny|ask] | NAME reset]: apps (HTML and JavaScript)
  service      service [list] | start|stop|restart|log|open|remove NAME | add NAME -- COMMAND | autostart NAME on|off | adopt|save NAME: background services
  hook         hook claude|codex|gemini: run by an agent's hooks to notify you
  welcome      the welcome page: what's here and how to get around
  notes        notes [all] | new | seen: release notes, and what's new since the last update
  update       update [--check] [--yes]: update the app to its latest release
  report       report [TEXT]: report a bug (shows it, asks, then sends it with gh or opens GitHub)
  github       github [status] [--yes]: install git and gh, sign in to GitHub, set git's name
  about        version, credits and licences
  version      the app tools' version
  help         this list

--json prints the answer as JSON: {"ok": true, ...} or
{"ok": false, "error": "..."}. Exit codes: 0 fine, 1 problems found,
2 error.

Settings live in ~/.config/mynx/ (see ~/AGENTS.md).
"""


class Usage(Failure):
    pass


def out(as_json, answer, text):
    """Prints the answer as JSON, or [text] for people."""
    if as_json:
        print(json.dumps(answer))
    elif text:
        print(text)


def config_dir():
    return os.path.join(os.path.expanduser("~"), ".config", "mynx")


def user_menu():
    return os.path.join(config_dir(), "menu.conf")


def menu_problems():
    """The menu reads its own file, so it checks it too (menu --check)."""
    if not os.path.isfile(user_menu()):
        return []
    run = subprocess.run([os.path.join(TOOLS, "bin", "menu"), "--check", user_menu()],
                         capture_output=True, text=True)
    problems = run.stdout.splitlines()
    if run.returncode != 0 and not problems:
        problems = [run.stderr.strip() or "menu --check failed"]
    return [{"file": "~/.config/mynx/menu.conf", "problems": problems}] if problems else []


def cmd_check(args, as_json):
    answer = request("check")
    answer["problems"] += menu_problems()
    lines = []
    for file in answer["problems"]:
        lines.append(file["file"])
        lines += ["  " + p for p in file["problems"]]
    out(as_json, answer, "\n".join(lines) or "No problems in ~/.config/mynx")
    return 1 if answer["problems"] else 0


def cmd_settings(args, as_json):
    answer = request("settings")
    lines = []
    for s in answer["settings"]:
        extra = ", ".join(s["choices"]) if s["choices"] else f"default {s['default']}"
        lines += [f"{s['key']} = {s['value']}  ({extra})", "  " + s["description"]]
    lines += [f"settings.conf: {p}" for p in answer["problems"]]
    out(as_json, answer, "\n".join(lines))
    return 1 if answer["problems"] else 0


def cmd_get(args, as_json):
    if len(args) != 1:
        raise Usage("usage: mynx get KEY")
    for s in request("settings")["settings"]:
        if s["key"] == args[0]:
            out(as_json, {"ok": True, "key": s["key"], "value": s["value"]}, s["value"])
            return 0
    raise Failure(f"unknown setting '{args[0]}' (mynx settings lists them)")


def cmd_set(args, as_json):
    if len(args) < 2:
        raise Usage("usage: mynx set KEY VALUE")
    answer = request("set", args[0], " ".join(args[1:]))
    out(as_json, answer, f"{answer['key']} = {answer['value']}")
    return 0


def cmd_reset(args, as_json):
    if len(args) != 1:
        raise Usage("usage: mynx reset KEY|all")
    answer = request("reset", args[0])
    if args[0] == "all":
        out(as_json, answer, "All settings back to their defaults")
    else:
        out(as_json, answer, f"{answer['key']} = {answer['value']} (default)")
    return 0


def cmd_theme(args, as_json):
    sub = args[0] if args else "list"
    if sub == "list" and len(args) <= 1:
        answer = request("themes")
        lines = []
        for t in answer["themes"]:
            mark = "*" if t["name"] == answer["current"] else " "
            where = "" if t["source"] == "built-in" else f"  ({t['source']})"
            lines.append(f"{mark} {t['name']}{where}")
        out(as_json, answer, "\n".join(lines))
        return 0
    if sub == "show" and len(args) == 2:
        answer = request("theme-show", args[1])
        if as_json:
            out(as_json, answer, None)
        else:
            sys.stdout.write(answer["text"])
        return 0
    if sub == "set" and len(args) == 2:
        answer = request("theme-set", args[1])
        out(as_json, answer, f"Theme: {answer['name']}")
        return 0
    if sub == "reset" and len(args) == 1:
        answer = request("theme-reset")
        out(as_json, answer, f"Theme: {answer['name']} (the default)")
        return 0
    raise Usage("usage: mynx theme [list] | show NAME | set NAME | reset")


def cmd_keybar(args, as_json):
    sub = args[0] if args else "list"
    if sub == "list" and len(args) <= 1:
        answer = request("keybars")
        bars = answer["keybars"]
        width = max((len(b["name"]) for b in bars), default=0)
        lines = []
        for b in bars:
            kind = "built-in" if not b["file"] else "edited" if b["builtIn"] else "yours"
            lines.append(f"{b['name']:<{width}}  {kind:<8} {b['file'] or ''}".rstrip())
        out(as_json, answer, "\n".join(lines))
        return 0
    if sub == "show" and len(args) == 2:
        answer = request("keybar-show", args[1])
        if as_json:
            out(as_json, answer, None)
        else:
            sys.stdout.write(answer["text"])
        return 0
    if sub == "edit" and len(args) == 2:
        answer = request("keybar-edit", args[1])
        out(as_json, answer, f"Edit {answer['file']}, then run mynx check.\n"
                             f"(mynx edit keybars is an editor for it.)")
        return 0
    if sub == "reset" and len(args) == 2:
        answer = request("keybar-reset", args[1])
        out(as_json, answer, f"{args[1]}: back to the built-in bar")
        return 0
    raise Usage("usage: mynx keybar [list] | show NAME | edit NAME | reset NAME")


def cmd_menu(args, as_json):
    sub = args[0] if args else "show"
    built_in = os.path.join(TOOLS, "menu.conf")
    if sub == "show" and len(args) <= 1:
        mine = os.path.isfile(user_menu())
        with open(user_menu() if mine else built_in) as f:
            text = f.read()
        file = "~/.config/mynx/menu.conf" if mine else None
        if as_json:
            out(as_json, {"ok": True, "file": file, "text": text}, None)
        else:
            sys.stdout.write(text)
        return 0
    if sub == "edit" and len(args) == 1:
        if not os.path.isfile(user_menu()):
            os.makedirs(config_dir(), exist_ok=True)
            shutil.copyfile(built_in, user_menu())
            record("menu edit")
        out(as_json, {"ok": True, "file": "~/.config/mynx/menu.conf"},
            "Edit ~/.config/mynx/menu.conf, then run mynx check.\n"
            "(mynx edit menu is an editor for it.)")
        return 0
    if sub == "reset" and len(args) == 1:
        if not os.path.isfile(user_menu()):
            raise Failure("the menu is already the built-in menu")
        os.remove(user_menu())
        record("menu reset")
        out(as_json, {"ok": True}, "Menu: back to the built-in one")
        return 0
    raise Usage("usage: mynx menu [show] | edit | reset")


OPEN_USAGE = "usage: mynx open URL | FILE [--with mynx|android] [--edit]"
VIEWERS = {"picture": "mynx's picture viewer", "markdown": "mynx's Markdown viewer", "code": "mynx's code viewer",
           "text": "mynx's text viewer", "audio": "mynx's audio player", "video": "mynx's video player",
           "pdf": "mynx's PDF viewer", "html": "mynx's page viewer"}


def cmd_open(args, as_json):
    """A link opens in the browser; a file in mynx's viewer or another
    app, asking which in a terminal unless --with says."""
    words, target, with_, edit = list(args), [], None, False
    while words:
        word = words.pop(0)
        if word == "--with" and words and words[0] in ("mynx", "android") and with_ is None:
            with_ = words.pop(0)
        elif word == "--edit":
            edit = True
        elif word.startswith("-") and word != "-" or target:
            raise Usage(OPEN_USAGE)
        else:
            target.append(word)
    if not target:
        raise Usage(OPEN_USAGE)
    arg = target[0]
    if arg.startswith("file://"):
        path = urllib.parse.unquote(urllib.parse.urlparse(arg).path)
    elif re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", arg) and not os.path.exists(arg):
        if with_ or edit:
            raise Usage("--with and --edit are for files, not links")
        out(as_json, request("open-url", arg), None)
        return 0
    else:
        path = os.path.abspath(arg)
    if with_ is None and not as_json and sys.stdin.isatty() and sys.stdout.isatty():
        with_ = ask_open_with(path)
    answer = request("open-file", path, with_ or "default", "1" if edit else "0")
    out(as_json, answer, None)
    return 0


def ask_open_with(path):
    """In a terminal: mynx's viewer or another app, Enter taking the
    setting's choice. None (the setting decides) for a file mynx can't view."""
    kind = request("open-file-kind", path)
    name = os.path.basename(path)
    if kind["kind"] is None:
        print(f"{name} opens with another Android app")
        return None
    choices = ["mynx", "android"]
    default = choices.index(kind["with"]) + 1
    labels = [VIEWERS.get(kind["kind"], "mynx's viewer"), "another Android app"]
    print(f"Open {name} with:")
    for i, label in enumerate(labels, 1):
        print(f"  {i}) {label}" + (" (default)" if i == default else ""))
    while True:
        print(f"Choose [{default}]:", end=" ", flush=True)
        line = sys.stdin.readline()
        if not line:
            print()
            raise Failure("nothing chosen")
        answer = line.strip() or str(default)
        if answer in ("1", "2"):
            return choices[int(answer) - 1]


VIBRATE_USAGE = ("usage: mynx vibrate [MS] [--strength PCT] | effect NAME\n"
                 "         | wave STEP... [--repeat] | chain PRIM... | list | stop")


def cmd_vibrate(args, as_json):
    """effect, wave and chain wait until the vibration ends; Ctrl+C
    stops it (the normal end of a repeating wave)."""
    sub, rest = (args[0], list(args[1:])) if args else (None, [])
    if sub == "list" and not rest:
        answer = request("vibrate-list")
        out(as_json, answer, vibrator_text(answer))
    elif sub == "stop" and not rest:
        out(as_json, request("vibrate-stop"), None)
    elif sub == "effect" and len(rest) == 1:
        out(as_json, request("vibrate-effect", rest[0]), None)
    elif sub == "wave" and [a for a in rest if a != "--repeat"]:
        repeat = "--repeat" in rest
        steps = [a for a in rest if a != "--repeat"]
        if repeat and not as_json:
            print("Vibrating: Ctrl+C stops", file=sys.stderr, flush=True)
        answer = request("vibrate-wave", *steps, *(["repeat"] if repeat else []), answer_on_interrupt=repeat)
        out(as_json, answer, None)
    elif sub == "chain" and rest:
        out(as_json, request("vibrate-chain", *rest), None)
    elif sub in ("list", "stop", "effect", "wave", "chain"):
        raise Usage(VIBRATE_USAGE)
    else:
        out(as_json, request("vibrate", *vibrate_options(args)), None)
    return 0


def vibrate_options(args):
    words, ms, strength = list(args), [], []
    while words:
        word = words.pop(0)
        if word == "--strength" and words and not strength:
            strength = ["strength=" + words.pop(0)]
        elif not word.startswith("-") and not ms:
            ms = [word]
        else:
            raise Usage(VIBRATE_USAGE)
    return ms + strength


def vibrator_text(info):
    def word(value):
        return {True: "yes", False: "no"}.get(value, "unknown")

    lines = ["Strength control: " + word(info["amplitude_control"]), "Effects:"]
    lines += [f"  {name:<13} {word(supported)}" for name, supported in info["effects"].items()]
    lines.append("Chain primitives:")
    for name, primitive in info["primitives"].items():
        ms = f", {primitive['ms']} ms" if primitive["supported"] and primitive.get("ms") is not None else ""
        lines.append(f"  {name:<13} {word(primitive['supported'])}{ms}")
    return "\n".join(lines)


def cmd_clipboard(args, as_json):
    if args == ["get"]:
        answer = request("clipboard-get")
        if as_json:
            out(as_json, answer, None)
            return 0
        text = answer["text"]
        # A prompt right after the text would be hard to read.
        if text and not text.endswith("\n") and sys.stdout.isatty():
            text += "\n"
        sys.stdout.write(text)
        return 0
    if args[:1] == ["set"]:
        text = " ".join(args[1:]) if len(args) > 1 else sys.stdin.read()
        # Percent-encoded: a request holds one value per line.
        answer = request("clipboard-set", urllib.parse.quote(text, safe=""))
        out(as_json, answer, f"Copied {len(text)} character{'' if len(text) == 1 else 's'}")
        return 0
    raise Usage("usage: mynx clipboard get | set [TEXT]")


def cmd_share(args, as_json):
    if args[:1] == ["--text"]:
        text = " ".join(args[1:]) if len(args) > 1 else sys.stdin.read()
        answer = request("share-text", urllib.parse.quote(text, safe=""))
        out(as_json, answer, f"Sharing {len(text)} character{'' if len(text) == 1 else 's'}: pick an app on the phone")
        return 0
    if not args:
        raise Usage("usage: mynx share FILE... | --text [TEXT]")
    # A request holds one value per line.
    if any("\n" in a for a in args):
        raise Failure("can't share a file whose name has a line break")
    answer = request("share", *(os.path.abspath(a) for a in args))
    count = answer["count"]
    out(as_json, answer, f"Sharing {count} file{'' if count == 1 else 's'}: pick an app on the phone")
    return 0


LOCATION_USAGE = "usage: mynx location [--gps] [--timeout SECONDS] | --stream [--every SECONDS] [--gps]"


def cmd_location(args, as_json):
    options, stream = [], False
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--gps":
            options.append("gps")
        elif arg == "--stream":
            stream = True
        elif arg in ("--timeout", "--every") and rest:
            options.append(f"{'timeout' if arg == '--timeout' else 'interval'}={rest.pop(0)}")
        else:
            raise Usage(LOCATION_USAGE)
    # A stream never ends on its own; one fix has no interval.
    if any(o.startswith("timeout=" if stream else "interval=") for o in options):
        raise Usage(LOCATION_USAGE)
    if not stream:
        answer = request("location", *options)
        out(as_json, answer, fix_text(answer["location"]))
        return 0

    def show(fix):
        print(json.dumps(fix) if as_json else fix_text(fix), flush=True)

    try:
        request("location-stream", *options, on_line=show)
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        # The reader went away (| head): nothing more to say.
        sys.stdout = open(os.devnull, "w")
    return 0


def fix_text(fix):
    accuracy = f" ±{round(fix['accuracy'])} m" if fix.get("accuracy") is not None else ""
    when = time.strftime("%H:%M:%S", time.localtime(fix["time"] / 1000))
    return f"{fix['latitude']}, {fix['longitude']}{accuracy} {fix['provider']} {when}"


SENSOR_USAGE = "usage: mynx sensor list | NAME [--timeout SECONDS] | NAME --stream [--rate HZ]"


def cmd_sensor(args, as_json):
    if args[:1] == ["list"]:
        if len(args) > 1:
            raise Usage(SENSOR_USAGE)
        answer = request("sensor-list")
        width = max((len(s["name"]) for s in answer["sensors"]), default=0)
        out(as_json, answer, "\n".join(
            f"{s['name']:<{width}} {' '.join(s['values'])} {s['unit']}".rstrip() for s in answer["sensors"]))
        return 0
    names, options, stream = [], [], False
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--stream":
            stream = True
        elif arg in ("--timeout", "--rate") and rest:
            options.append(f"{arg[2:]}={rest.pop(0)}")
        elif not arg.startswith("-"):
            names.append(arg)
        else:
            raise Usage(SENSOR_USAGE)
    # A stream never ends on its own; one reading has no rate.
    if len(names) != 1 or any(o.startswith("timeout=" if stream else "rate=") for o in options):
        raise Usage(SENSOR_USAGE)
    if not stream:
        answer = request("sensor", *names, *options)
        out(as_json, answer, reading_text(answer["reading"]))
        return 0

    def show(reading):
        if as_json:
            line = json.dumps(reading)
        else:
            when = reading["time"] / 1000
            line = f"{time.strftime('%H:%M:%S', time.localtime(when))}.{reading['time'] % 1000:03d} {reading_text(reading)}"
        print(line, flush=True)

    try:
        request("sensor-stream", *names, *options, on_line=show)
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        sys.stdout = open(os.devnull, "w")
    return 0


def reading_text(reading):
    values = reading["values"]
    if len(values) == 1:
        text = " ".join(str(v) for v in values.values())
    else:
        text = " ".join(f"{k}={v}" for k, v in values.items())
    return f"{text} {reading['unit']}".rstrip()


BATTERY_USAGE = "usage: mynx battery [--stream [--every SECONDS]]"


def cmd_battery(args, as_json):
    options, stream = [], False
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--stream":
            stream = True
        elif arg == "--every" and rest:
            options.append(f"interval={rest.pop(0)}")
        else:
            raise Usage(BATTERY_USAGE)
    # One reading has no interval.
    if options and not stream:
        raise Usage(BATTERY_USAGE)
    if not stream:
        answer = request("battery")
        out(as_json, answer, battery_text(answer["battery"]))
        return 0

    def show(battery):
        if as_json:
            line = json.dumps(battery)
        else:
            line = f"{time.strftime('%H:%M:%S', time.localtime(battery['time'] / 1000))} {battery_line(battery)}"
        print(line, flush=True)

    try:
        request("battery-stream", *options, on_line=show)
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        sys.stdout = open(os.devnull, "w")
    return 0


def battery_text(b):
    """The whole reading, one line each; what the phone doesn't say is left out."""
    status = battery_status(b)
    if b["status"] == "charging" and b["time_to_full"] is not None:
        status += f", full in {duration_text(b['time_to_full'])}"
    current = None
    if b["current"] is not None:
        current = amps_text(b["current"])
        if b["current_average"] is not None:
            current += f" (average {abs(b['current_average']):.2f} A)"
    rows = [
        ("Level", None if b["percent"] is None else f"{b['percent']} %"),
        ("Status", status),
        ("Temperature", None if b["temperature"] is None else f"{b['temperature']:.1f} °C"),
        ("Health", b["health"]),
        ("Voltage", None if b["voltage"] is None else f"{b['voltage']:.2f} V"),
        ("Current", current),
        ("Charge", None if b["charge"] is None else f"{round(b['charge'])} mAh"),
        ("Cycles", b["cycles"]),
        ("Technology", b["technology"]),
        ("Battery saver", "on" if b["battery_saver"] else "off"),
        ("Thermal", b["thermal"]),
    ]
    return "\n".join(f"{name:<14} {value}" for name, value in rows if value is not None)


def battery_line(b):
    """A stream's line: level, status, temperature, current, and what's unusual."""
    parts = [f"{b['percent']} %" if b["percent"] is not None else None, battery_status(b),
             None if b["temperature"] is None else f"{b['temperature']:.1f} °C",
             None if b["current"] is None else amps_text(b["current"])]
    line = " ".join(p for p in parts if p)
    extra = (["battery saver"] if b["battery_saver"] else []) + \
        ([f"thermal {b['thermal']}"] if b["thermal"] not in (None, "none") else [])
    return ", ".join([line] + extra)


def battery_status(b):
    plugged = {"ac": "AC", "usb": "USB", "wireless": "wireless", "dock": "dock"}.get(b["plugged"])
    return f"{b['status']} ({plugged})" if plugged else b["status"]


def amps_text(amps):
    return f"{abs(amps):.2f} A {'out' if amps < 0 else 'in'}"


def duration_text(seconds):
    minutes = max(1, round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


CAMERA_USAGE = "usage: mynx camera FILE [--quick front|back]"


def cmd_camera(args, as_json):
    files, facing = [], None
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--quick" and rest:
            facing = rest.pop(0)
        elif not arg.startswith("-"):
            files.append(arg)
        else:
            raise Usage(CAMERA_USAGE)
    if len(files) != 1:
        raise Usage(CAMERA_USAGE)
    path = os.path.abspath(files[0])
    answer = request("camera", path) if facing is None else request("camera-quick", path, facing)
    out(as_json, answer, f"Saved {answer['file']} ({size_text(answer['bytes'])})")
    return 0


def size_text(size):
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{round(size / 1024)} KB"
    return f"{size / 1024 / 1024:.1f} MB"


def cmd_torch(args, as_json):
    if not (args[:1] == ["on"] and len(args) <= 2 or args == ["off"]):
        raise Usage("usage: mynx torch on [PERCENT] | off")
    answer = request("torch", *args)
    out(as_json, answer, None)
    return 0


STORAGE_USAGE = "usage: mynx storage [status] | allow"


def cmd_storage(args, as_json):
    if args not in ([], ["status"], ["allow"]):
        raise Usage(STORAGE_USAGE)
    answer = request("storage", *args)
    asked = answer.get("asked")
    if asked == "settings":
        text = ("Android's settings are open: turn on \"Allow access to manage all files\", "
                "then come back. mynx storage checks.")
    elif asked == "dialog":
        text = "Android asks on the phone's screen: allow it. mynx storage checks."
    elif answer["access"] == "all":
        text = "Phone storage: all files"
    else:
        text = "Phone storage: only some files (mynx storage allow asks for all)"
    out(as_json, answer, text)
    return 0


ROTATION_USAGE = "usage: mynx rotation [status] | lock [portrait|landscape] [--pid PID] | unlock"


def cmd_rotation(args, as_json):
    """The lock is held by the program that ran mynx (or --pid): it ends
    when that program does, so a crash can't leave the screen stuck."""
    sub, rest = (args[0], list(args[1:])) if args else ("status", [])
    if sub == "lock":
        pid, side = os.getppid(), []
        while rest:
            word = rest.pop(0)
            if word == "--pid" and rest and rest[0].isdigit():
                pid = int(rest.pop(0))
            elif word in ("portrait", "landscape") and not side:
                side = [word]
            else:
                raise Usage(ROTATION_USAGE)
        answer = request("rotation", "lock", str(pid), *side)
    elif sub in ("unlock", "status") and not rest:
        answer = request("rotation", sub)
    else:
        raise Usage(ROTATION_USAGE)
    locked = answer["locked"]
    text = {"no": "free", "current": "locked as it is"}.get(locked, f"locked to {locked}")
    out(as_json, answer, "Rotation: " + text)
    return 0


AUDIO_USAGE = "usage: mynx audio play FILE | record FILE [--seconds N] [--rate HZ]"


def cmd_audio(args, as_json):
    what, rest = (args[0], list(args[1:])) if args else (None, [])
    files, options = [], []
    while rest:
        arg = rest.pop(0)
        if what == "record" and arg in ("--seconds", "--rate") and rest:
            options.append(f"{arg[2:]}={rest.pop(0)}")
        elif not arg.startswith("-"):
            files.append(arg)
        else:
            raise Usage(AUDIO_USAGE)
    if what not in ("play", "record") or len(files) != 1:
        raise Usage(AUDIO_USAGE)
    path = os.path.abspath(files[0])
    if what == "play":
        out(as_json, request("audio-play", path), None)
        return 0
    seconds = next((o.split("=", 1)[1] for o in options if o.startswith("seconds=")), None)

    def started(_):
        if not as_json:
            print(f"Recording to {path} for {seconds} s" if seconds else f"Recording to {path}: Ctrl+C stops",
                  file=sys.stderr, flush=True)

    answer = request("audio-record", path, *options, on_line=started, answer_on_interrupt=True)
    out(as_json, answer, f"Saved {answer['file']} ({size_text(answer['bytes'])}, {answer['seconds']} s)")
    return 0


SERVICE_USAGE = """\
usage: mynx service [list]
       mynx service start|stop|restart|open|remove NAME
       mynx service log NAME [-n LINES]
       mynx service add NAME [--autostart] [--restart no|on-failure|always]
             [--cwd DIR] [--restart-limit N] [--restart-delay S]
             [--stop-timeout S] [--] COMMAND...
       mynx service autostart NAME on|off
       mynx service adopt NAME
       mynx service save NAME [--command COMMAND]"""
SERVICES_FILE = "~/.config/mynx/services.conf"
SERVICE_ADD_OPTIONS = ("--cwd", "--restart", "--restart-limit", "--restart-delay", "--stop-timeout")
SERVICE_DONE = {"start": "started", "stop": "stopped", "restart": "restarted", "open": None,
                "remove": f"removed from {SERVICES_FILE}"}


def cmd_service(args, as_json):
    sub, rest = (args[0], list(args[1:])) if args else ("list", [])
    if sub == "list" and not rest:
        answer = request("service-list")
        out(as_json, answer, services_table(answer["services"], time.time()))
        return 0
    if sub in SERVICE_DONE and len(rest) == 1:
        name = rest[0]
        answer = request(f"service-{sub}", name)
        done = SERVICE_DONE[sub]
        out(as_json, answer, f"{name}: {done}" if done else None)
        return 0
    if sub == "log" and rest:
        name, options = rest[0], rest[1:]
        if options and not (len(options) == 2 and options[0] == "-n" and options[1].isdigit()):
            raise Usage(SERVICE_USAGE)
        answer = request("service-log", name, *options[1:])
        if as_json:
            out(as_json, answer, None)
        else:
            text = answer["log"]
            sys.stdout.write(text if not text or text.endswith("\n") else text + "\n")
        return 0
    if sub == "add" and rest:
        return service_add(rest, as_json)
    if sub == "autostart" and len(rest) == 2 and rest[1] in ("on", "off"):
        name, on = rest[0], rest[1] == "on"
        answer = request("service-set", name, f"autostart={'yes' if on else 'no'}")
        out(as_json, answer, f"{name}: autostart on (it starts when the app starts)" if on else f"{name}: autostart off")
        return 0
    if sub == "adopt" and len(rest) == 1:
        shell = os.environ.get("MYNX_SHELL", "")
        if not shell.isdigit():
            raise Failure("mynx service adopt only works in one of the app's tabs")
        answer = request("service-adopt", rest[0], shell)
        out(as_json, answer, f"This tab is now the service {rest[0]}. It isn't saved:\n"
                             f"mynx service save {rest[0]} keeps it in {SERVICES_FILE}.")
        return 0
    if sub == "save" and len(rest) in (1, 3):
        extra = []
        if len(rest) == 3:
            if rest[1] != "--command":
                raise Usage(SERVICE_USAGE)
            extra = [f"command={rest[2]}"]
        answer = request("service-save", rest[0], *extra)
        out(as_json, answer, f"Saved {rest[0]} to {SERVICES_FILE}")
        return 0
    raise Usage(SERVICE_USAGE)


def service_add(rest, as_json):
    name = rest.pop(0)
    if name.startswith("-"):
        raise Usage(SERVICE_USAGE)
    options, autostart = {}, False
    while rest and rest[0].startswith("-"):
        arg = rest.pop(0)
        if arg == "--":
            break
        if arg == "--autostart":
            autostart = True
        elif arg in SERVICE_ADD_OPTIONS and rest:
            options[arg[2:]] = rest.pop(0)
        else:
            raise Usage(SERVICE_USAGE)
    if not rest:
        raise Usage(SERVICE_USAGE)
    # One argument is shell text as it is ("cd site && make serve");
    # several are words, quoted where they need it.
    command = rest[0] if len(rest) == 1 else shlex.join(rest)
    cwd = options.pop("cwd", None)
    fields = [f"command={command}"]
    if cwd is not None:
        fields.append(f"cwd={cwd if cwd.startswith('~') else os.path.abspath(cwd)}")
    if autostart:
        fields.append("autostart=yes")
    fields += [f"{key}={value}" for key, value in options.items()]
    answer = request("service-add", name, *fields)
    out(as_json, answer, f"Added {name} to {SERVICES_FILE}.\nStart it: mynx service start {name}")
    return 0


def services_table(services, now):
    """NAME STATE UP RESTARTS, in 56 columns; unsaved ones marked *."""
    if not services:
        return ("No services yet. Add one, for example:\n"
                "  mynx service add web -- python3 -m http.server 8080")
    rows = []
    for s in services:
        state = s["state"]
        if state in ("stopped", "failed") and s.get("exit_code") is not None:
            state += f" ({s['exit_code']})"
        up = "-"
        if state in ("running", "stopping") and s.get("started"):
            up = uptime_text(now - s["started"] / 1000)
        rows.append((s["name"] + ("" if s.get("saved", True) else "*"), state, up, str(s.get("restarts", 0))))
    lines = [f"{'NAME':<21} {'STATE':<14} {'UP':>8} {'RESTARTS':>8}"]
    lines += [f"{n:<21} {st:<14} {up:>8} {r:>8}" for n, st, up, r in rows]
    if any(not s.get("saved", True) for s in services):
        lines.append("* unsaved: mynx service save NAME keeps it")
    return "\n".join(lines)


def uptime_text(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"
    return f"{seconds // 86400}d {seconds % 86400 // 3600}h"


APP_USAGE = """\
usage: mynx app [list]
       mynx app open|reload|shortcut NAME
       mynx app log NAME [-n N]
       mynx app permissions [NAME]
       mynx app permissions NAME PERMISSION allow|deny|ask
       mynx app permissions NAME reset"""
WEB_APP_NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?")  # a DNS label (core's isWebAppName)


def app_log_dir():
    """/tmp/.mynx/apps, beside the requests folder (/tmp/.mynx/requests)."""
    requests = os.environ.get("MYNX_REQUESTS") or "/tmp/.mynx/requests"
    return os.path.join(os.path.dirname(os.path.normpath(requests)), "apps")


def cmd_app(args, as_json):
    sub, rest = (args[0], list(args[1:])) if args else ("list", [])
    if sub == "list" and not rest:
        answer = request("app-list")
        out(as_json, answer, apps_table(answer["apps"]))
        return 0
    if sub == "open" and len(rest) == 1:
        answer = request("app-open", rest[0])
        text = f"Opened {rest[0]}"
        if answer.get("started_service"):
            text += "\n(and started its service: closing the app stops it)"
        out(as_json, answer, text)
        return 0
    if sub == "reload" and len(rest) == 1:
        out(as_json, request("app-reload", rest[0]), f"Reloaded {rest[0]}")
        return 0
    if sub == "shortcut" and len(rest) == 1:
        answer = request("app-shortcut", rest[0])
        out(as_json, answer, f"Android asks whether to add {rest[0]} to the home screen: answer it on the phone")
        return 0
    if sub == "permissions" and len(rest) <= 1:
        answer = request("app-permissions", *rest)
        out(as_json, answer, permissions_text(answer["apps"]))
        return 0
    if sub == "permissions" and len(rest) == 2 and rest[1] == "reset":
        answer = request("app-permission-set", *rest)
        out(as_json, answer, f"{rest[0]}: every permission is asked the next time")
        return 0
    if sub == "permissions" and len(rest) == 3:
        # Core checks the words, as for a hand edit of the file.
        name, permission, value = rest
        answer = request("app-permission-set", name, permission, value)
        text = {"allow": f"{name} may use {permission}", "deny": f"{name} may not use {permission}"}
        out(as_json, answer, text.get(value, f"{name}: {permission} is asked the next time"))
        return 0
    if sub == "log" and len(rest) in (1, 3):
        name, count = rest[0], 100
        if len(rest) == 3:
            if rest[1] != "-n" or not rest[2].isdigit():
                raise Usage(APP_USAGE)
            count = int(rest[2])
        return app_log(name, count, as_json)
    raise Usage(APP_USAGE)


def apps_table(apps):
    """NAME LABEL KIND in 56 columns, each app's app.conf problems under it."""
    if not apps:
        return ("No apps yet. Make one: a folder in ~/apps with an\n"
                "index.html (see /opt/mynx/docs/apps.md).")
    lines = [f"{'NAME':<16} {'LABEL':<20} KIND"]
    for app in apps:
        lines.append(f"{app['name']:<16} {app['label']:<20} {app['kind']}")
        lines += ["  " + problem for problem in app.get("problems") or []]
    return "\n".join(lines)


def permissions_text(apps):
    """Each app's answer for each permission, in 56 columns."""
    if not apps:
        return "No apps yet, and no answers kept for any\n(~/.config/mynx/app-permissions.conf)."
    lines = []
    for app in apps:
        lines.append(f"{app['name']} ({app['label'] if app.get('installed') else 'not installed'})")
        lines += [f"  {permission:<14} {value}" for permission, value in app["permissions"].items()]
    lines.append("ask: asked the first time the app uses it")
    return "\n".join(lines)


def app_log(name, count, as_json):
    """The app writes the log; nothing asks it (the screen may be closed)."""
    if not WEB_APP_NAME.fullmatch(name):
        raise Failure(f"'{name}' can't be an app's name (a-z, 0-9 and -)")
    path = os.path.join(app_log_dir(), name + ".log")
    try:
        with open(path, errors="replace") as f:
            lines = f.readlines()
    except FileNotFoundError:
        raise Failure(f"no log for {name} yet ({path}): it starts when the app opens "
                      f"(mynx app open {name})") from None
    text = "".join(lines[-count:] if count else [])
    if as_json:
        out(as_json, {"ok": True, "name": name, "log": text}, None)
    else:
        sys.stdout.write(text if not text or text.endswith("\n") else text + "\n")
    return 0


USB_USAGE ="usage: mynx usb [list] | allow [DEVICE] | url [PORT] | path [PORT] | monitor [PORT] [--baud N]"
# The serial monitor's command (tools/bin/serial), next to this library.
SERIAL_MONITOR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "bin", "serial")


def cmd_usb(args, as_json):
    sub, rest = (args[0], args[1:]) if args else ("list", [])
    if sub == "list" and not rest:
        answer = request("usb-list")
        out(as_json, answer, usb_text(answer["devices"]))
        return 0
    if sub == "allow" and len(rest) <= 1:
        answer = request("usb-allow", *rest)
        device = answer["device"]
        lines = [f"Allowed: {usb_label(device)}"]
        if device.get("driver") is None:
            lines.append(f"{'raw USB':<8} {device['id']}")
        for port in device["ports"]:
            lines += [f"{port['name']:<8} {port['path']}", f"{'':<8} {port['url']}"]
        if device.get("error"):
            lines.append(f"but {device['error']}")
        out(as_json, answer, "\n".join(lines))
        return 0
    if sub == "monitor" and not as_json:
        os.execv(SERIAL_MONITOR, [SERIAL_MONITOR, *rest])
    if sub in ("url", "path") and len(rest) <= 1:
        found = ports.serial_ports()
        if rest:
            found = [port for port in found if port["name"] == rest[0]]
            if not found:
                raise Failure(f"no port {rest[0]} (mynx usb and mynx bt list them)")
        if not found:
            raise Failure("no serial port (mynx usb and mynx bt list them)")
        if len(found) > 1:
            raise Failure(f"{len(found)} ports: say which ({', '.join(p['name'] for p in found)})")
        port = found[0]
        out(as_json, {"ok": True, "url": port["url"], "path": port["path"], "name": port["name"]}, port[sub])
        return 0
    raise Usage(USB_USAGE)


def usb_label(device):
    return f"{device.get('product') or 'USB device'} ({device['ids']})"


def usb_text(devices):
    """Each port with its path and URL, a device with no serial driver its
    raw USB node; devices without ports say why."""
    if not devices:
        return ("No USB device. Connect one with a USB-C OTG adapter or\n"
                "cable; Android asks whether mynx may use it.")
    lines = []
    for device in devices:
        label = usb_label(device)
        for port in device["ports"]:
            lines += [f"{port['name']:<8} {label}{', in use' if port['in_use'] else ''}",
                      f"  {port['path']}{' (waiting: a program has the URL)' if port.get('waiting') else ''}",
                      f"  {port['url']}"]
        if not device["allowed"]:
            lines += [f"{label}: not allowed", f"  mynx usb allow {device['ids']} (app on screen)"]
        elif device.get("driver") is None:
            # No serial driver: Debian's tools reach it through its node (libusb, picotool, …).
            lines += [f"{label}: raw USB", f"  {device['id']}"]
        elif device.get("error"):
            lines.append(f"{label}: {device['error']}")
        elif not device["ports"]:
            lines += [f"{label}: no port yet; the app is opening it",
                      f"  if it stays so: mynx usb allow {device['ids']}"]
    if any(device["ports"] for device in devices):
        lines.append("A serial monitor: mynx usb monitor [PORT]")
    return "\n".join(lines)


BT_USAGE = "usage: mynx bt [list] | bind DEVICE [PORT] | unbind PORT|DEVICE | settings"


def cmd_bt(args, as_json):
    sub, rest = (args[0], args[1:]) if args else ("list", [])
    if sub == "list" and not rest:
        answer = request("bt-list")
        out(as_json, answer, bt_text(answer))
        return 0
    if sub == "bind" and 1 <= len(rest) <= 2:
        answer = request("bt-bind", *rest)
        out(as_json, answer, bound_text(answer["port"]))
        return 0
    if sub == "unbind" and len(rest) == 1:
        answer = request("bt-unbind", rest[0])
        out(as_json, answer, "Removed " + ", ".join(answer["removed"]))
        return 0
    if sub == "settings" and not rest:
        out(as_json, request("bt-settings"), None)
        return 0
    raise Usage(BT_USAGE)


def bound_text(port, kind=None):
    """A port `bt bind` or `ble bind` made: its path and URL."""
    head = f"{port['name']:<8} {bt_label(port.get('device'), port['address'])}"
    lines = [f"{head}, {kind}" if kind else head, f"  {port['path']}"]
    if port.get("url"):
        lines.append(f"  {port['url']}")
    lines.append("The link opens when a program opens the port.")
    return "\n".join(lines)


def bt_label(name, address):
    return f"{name} ({address})" if name else address


def bt_text(answer):
    """The paired devices, then each bound port with its path, URL and
    whether it's linked."""
    lines = [] if answer["enabled"] else ["Bluetooth is off: turn it on in Android."]
    devices, bound = answer["devices"], answer["ports"]
    if devices:
        lines.append("Paired devices:")
    for device in devices:
        label = bt_label(device.get("name"), device["address"])
        if device.get("port"):
            label += f": {device['port']}"
        elif device["type"] == "le":
            label += ": Bluetooth LE only (mynx ble)"
        lines.append(f"  {label}")
    if answer["enabled"] and not devices:
        lines += ["No paired device. Pair a device in Android's", "Bluetooth settings: mynx bt settings"]
    for port in bound:
        if port["linked"]:
            state = ", linked"
        elif port.get("error"):
            state = f": {port['error']}"
        else:
            state = ", not linked"
        kind = " (BLE UART)" if port["name"].startswith("nus") else ""
        lines += [f"{port['name']:<8} {port.get('device') or port['address']}{kind}{state}"
                  f"{', in use' if port['in_use'] else ''}",
                  f"  {port['path']}{' (waiting: a program has the URL)' if port.get('waiting') else ''}"]
        if port.get("url"):
            lines.append(f"  {port['url']}")
    if any(port.get("url") for port in bound):
        lines.append("A serial monitor: mynx usb monitor [PORT]")
    elif devices and not bound:
        lines.append("A port for one: mynx bt bind DEVICE")
    return "\n".join(lines)


BLE_USAGE = ("usage: mynx ble scan [--seconds N] [--name TEXT] [--service UUID] [--all] [--stream]"
             " | services DEVICE | read DEVICE CHAR [--as FORMAT]"
             " | write DEVICE CHAR VALUE [--as FORMAT] [--no-response]"
             " | notify DEVICE CHAR [--as FORMAT] | connect DEVICE"
             " | bind DEVICE [nusN] | unbind PORT|DEVICE")

# The UART services `ble bind` finds, as people know them.
BLE_UART_KINDS = {"nordic-uart": "Nordic UART", "hm-10": "HM-10"}

# What each subcommand takes: positional arguments, options with a value, bare options.
BLE_ARGS = {
    "scan": (0, ("seconds", "name", "service"), ("all", "stream")),
    "services": (1, (), ()),
    "read": (2, ("as",), ()),
    "write": (3, ("as",), ("no-response",)),
    "notify": (2, ("as",), ()),
    "connect": (1, (), ()),
}


def cmd_ble(args, as_json):
    sub = args[0] if args else None
    rest = args[1:]
    if sub == "bind" and 1 <= len(rest) <= 2 and not any(a.startswith("--") for a in rest):
        answer = request("ble-bind", *rest)
        out(as_json, answer, bound_text(answer["port"], BLE_UART_KINDS.get(answer.get("kind"), answer.get("kind"))))
        return 0
    if sub == "unbind" and len(rest) == 1 and not rest[0].startswith("--"):
        answer = request("ble-unbind", rest[0])
        out(as_json, answer, "Removed " + ", ".join(answer["removed"]))
        return 0
    if sub not in BLE_ARGS:
        raise Usage(BLE_USAGE)
    count, valued, bare = BLE_ARGS[sub]
    positional, options, stream = [], [], sub in ("notify", "connect")
    rest = list(args[1:])
    while rest:
        arg = rest.pop(0)
        # Only --words are options: a value may be a negative number.
        if not arg.startswith("--"):
            positional.append(arg)
        elif arg[2:] in valued and rest:
            options.append(f"{arg[2:]}={rest.pop(0)}")
        elif arg == "--stream" and sub == "scan":
            stream = True
        elif arg[2:] in bare:
            options.append(arg[2:])
        else:
            raise Usage(BLE_USAGE)
    if len(positional) != count:
        raise Usage(BLE_USAGE)
    name = f"ble-{sub}"
    if sub == "scan" and stream:
        # A stream runs until Ctrl+C.
        if any(o.startswith("seconds=") for o in options):
            raise Usage(BLE_USAGE)
        name = "ble-scan-stream"
    if not stream:
        answer = request(name, *positional, *options)
        out(as_json, answer, BLE_TEXT[sub](answer, "all" in options))
        return 0

    def show(line):
        if as_json:
            print(json.dumps(line), flush=True)
        else:
            text = BLE_LINE[sub](line)
            if text:
                print(text, flush=True)

    try:
        request(name, *positional, *options, on_line=show)
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        sys.stdout = open(os.devnull, "w")
    return 0


SIG_UUID = re.compile(r"0000([0-9a-f]{4})-0000-1000-8000-00805f9b34fb")


def short_uuid(uuid):
    """A 16-bit UUID where the SIG's base applies, else the full one."""
    match = SIG_UUID.fullmatch(uuid)
    return match.group(1) if match else uuid


def ble_device(device):
    return bt_label(device.get("name"), device["address"])


def stamp(ms):
    return f"{time.strftime('%H:%M:%S', time.localtime(ms / 1000))}.{ms % 1000:03d}"


def advert_head(advert):
    return f"{advert['address']}  {advert['rssi']:>4} dBm  {advert.get('name') or '(no name)'}"


def scan_text(answer, everything):
    if not answer["devices"]:
        if everything:
            return "No device found."
        return "No device found. Devices with no name and no\nservices too: mynx ble scan --all"
    lines = []
    for advert in answer["devices"]:
        lines.append(advert_head(advert) + ("" if advert["connectable"] else ", not connectable"))
        if advert["services"]:
            lines.append(hanging(f"  services {', '.join(short_uuid(u) for u in advert['services'])}"))
        for data in advert["manufacturer"]:
            lines.append(hanging(f"  maker 0x{data['company']:04x}: {data['hex']}"))
    return "\n".join(lines)


def hanging(text, width=56):
    """[text] wrapped, its later lines indented 2 more than its first."""
    import textwrap
    indent = " " * (len(text) - len(text.lstrip()) + 2)
    return textwrap.fill(text, width=width, subsequent_indent=indent, break_long_words=False,
                         break_on_hyphens=False)


def services_text(answer, _):
    lines = [f"{ble_device(answer['device'])}, MTU {answer['mtu']}"]
    for service in answer["services"]:
        lines.append(" ".join(filter(None, [short_uuid(service["uuid"]), service.get("name")])))
        for char in service["characteristics"]:
            head = "  " + " ".join(filter(None, [short_uuid(char["uuid"]), char.get("name")]))
            props = ", ".join(char["properties"])
            if len(f"{head}: {props}") <= 56:
                lines.append(f"{head}: {props}")
            else:
                lines += [head, f"    {props}"]
    return "\n".join(lines)


def ble_value(answer):
    """The value as asked, with its bytes when they aren't what's shown."""
    if answer["as"] == "hex":
        return answer["value"]
    return f"{answer['value']} (hex {answer['hex']})"


def write_text(answer, _):
    count = answer["bytes"]
    return f"Wrote {count} byte{'' if count == 1 else 's'} to {answer.get('name') or short_uuid(answer['char'])}"


def connect_line(line):
    if line["state"] == "connected":
        return (f"Connected to {ble_device(line['device'])}, MTU {line['mtu']}\n"
                "Other mynx ble commands use this link until Ctrl+C.")
    # The refusal that follows says why.
    return "Disconnected" if line["state"] == "disconnected" else None


BLE_TEXT = {
    "scan": scan_text,
    "services": services_text,
    "read": lambda answer, _: ble_value(answer),
    "write": write_text,
}

BLE_LINE = {
    "scan": lambda advert: f"{stamp(advert['time'])} {advert_head(advert)}",
    "notify": lambda value: f"{stamp(value['time'])} {ble_value(value)}",
    "connect": connect_line,
}


UF2_USAGE ="usage: mynx uf2 [list] | flash FILE [DEVICE]"


def cmd_uf2(args, as_json):
    sub, rest = (args[0], args[1:]) if args else ("list", [])
    try:
        if sub == "list" and not rest:
            found = [uf2_board(drive) for drive in uf2.find_drives()]
            lines = [f"{d['label'] or d['ids']}  {d['product'] or 'USB drive'} ({d['ids']})"
                     + (f": {d['model']}" if d["model"] else "") + (f"\n  {d['error']}" if d["error"] else "")
                     for d in found]
            out(as_json, {"ok": True, "drives": found},
                "\n".join(lines) or "No UF2 drive. Put the board in its bootloader (on a Pico,\n"
                                    "hold BOOTSEL while plugging it in).")
            return 0
        if sub == "flash" and len(rest) in (1, 2):
            return uf2_flash(rest[0], rest[1] if len(rest) > 1 else None, as_json)
    except uf2.Uf2Error as e:
        raise Failure(str(e))
    raise Usage(UF2_USAGE)


def uf2_open(drive):
    try:
        return uf2.UsbfsPipe(drive.node, drive.interface)
    except OSError as e:
        raise uf2.Uf2Error(f"can't open {drive.node}: {e.strerror}; is it allowed? (mynx usb)")


def uf2_board(drive):
    """A drive with what its INFO_UF2.TXT says, or why it couldn't be read."""
    found = {"ids": drive.ids, "product": drive.product, "node": drive.node,
             "label": None, "board": None, "model": None, "error": None}
    try:
        pipe = uf2_open(drive)
        try:
            info = uf2.read_drive(pipe)
            found.update(label=info.label, board=info.board, model=info.model)
        finally:
            pipe.close()
    except (uf2.Uf2Error, OSError) as e:
        found["error"] = str(e)
    return found


def uf2_flash(path, which, as_json):
    try:
        with open(path, "rb") as f:
            image = uf2.read_uf2(f.read())
    except OSError as e:
        raise Failure(f"{path}: {e.strerror}")
    except uf2.Uf2Error as e:
        raise Failure(f"{path}: {e}")
    drive = uf2.pick_drive(uf2.find_drives(), which)
    pipe = uf2_open(drive)
    started = time.monotonic()
    shown = sys.stderr.isatty() and not as_json
    try:
        info = uf2.read_drive(pipe)
        name = info.label or drive.ids
        if not as_json:
            print(f"{name} ({drive.product or 'USB drive'}, {drive.ids})" + (f": {info.model}" if info.model else ""))
            families = ", ".join(uf2.family_names(image.families)) or "no family"
            print(f"{families}, {image.blocks} blocks ({size_text(len(image.data))})")

        def progress(done):
            if shown:
                print(f"\rwriting... {done}/{image.blocks}", end="", file=sys.stderr, flush=True)

        try:
            uf2.flash(pipe, info, image, progress)
        finally:
            if shown:
                print(file=sys.stderr)
    finally:
        pipe.close()
    seconds = round(time.monotonic() - started, 1)
    out(as_json, {"ok": True, "file": os.path.abspath(path), "node": drive.node, "ids": drive.ids,
                  "label": info.label, "board": info.board, "model": info.model,
                  "blocks": image.blocks, "bytes": len(image.data), "seconds": seconds},
        f"Flashed in {seconds} s; the board restarts.")
    return 0


def cmd_fix_links(args, as_json):
    """proot fakes hard links with absolute symlinks, which break when an
    installer moves the folder it unpacked (arduino-cli's toolchains)."""
    if not args:
        raise Usage("usage: mynx fix-links DIR...")
    for folder in args:
        if not os.path.isdir(folder):
            raise Failure(f"{folder}: not a folder")
    fixed = {folder: links.fix_moved_links(folder) for folder in args}
    out(as_json, {"ok": True, "fixed": fixed},
        "\n".join(f"{folder}: fixed {n} link{'' if n == 1 else 's'}" for folder, n in fixed.items()))
    return 0


SOUND_USAGE = "usage: mynx sound [status] | start | install [--yes]"
# Keep in step with rootfs/Dockerfile, which puts them in new Debians.
SOUND_PACKAGES = "pulseaudio pulseaudio-utils libasound2-plugins alsa-utils"
SOUND_SERVER = "unix:/tmp/.mynx/sound/native"


def cmd_sound(args, as_json):
    sub = args[0] if args else "status"
    if sub == "status" and len(args) <= 1:
        return sound_status(as_json)
    if sub == "start" and len(args) == 1:
        out(as_json, start_sound(), "Sound device: started")
        return 0
    if sub == "install" and args[1:] in ([], ["--yes"]):
        return install_sound("--yes" in args)
    raise Usage(SOUND_USAGE)


def sound_status(as_json):
    server = os.environ.get("PULSE_SERVER") or SOUND_SERVER
    setting = next(s["value"] for s in request("settings")["settings"] if s["key"] == "sound-device")
    installed = bool(shutil.which("pulseaudio"))
    running = server_answers(server)
    if running:
        text = "on. Programs play through the phone's speaker."
    elif setting == "off":
        text = "off (mynx set sound-device on turns it on)"
    elif not installed:
        text = "not installed (mynx sound install installs it)"
    else:
        text = "not running (mynx sound start starts it)"
    out(as_json, {"ok": True, "setting": setting, "installed": installed, "running": running, "server": server},
        "Sound device: " + text)
    return 0


def start_sound():
    """Restarts the server and returns once the new one answers: the old
    one may answer until it has exited. sound-server writes its pid after
    the old one has gone and before Pulse opens its socket (after `mic`)."""
    server = os.environ.get("PULSE_SERVER") or SOUND_SERVER
    folder = os.path.dirname(server[len("unix:"):])
    old = read_text(os.path.join(folder, "pid"))
    answer = request("sound-start")
    deadline = time.monotonic() + 4 * float(os.environ.get("MYNX_TIMEOUT", "5"))
    while time.monotonic() < deadline:
        pid = read_text(os.path.join(folder, "pid"))
        if pid and pid != old and server_answers(server):
            return answer
        time.sleep(0.1)
    raise Failure(f"the sound device didn't start: see {os.path.join(folder, 'server.log')}")


def read_text(path):
    try:
        return read(path)
    except OSError:
        return None


def server_answers(server):
    if not server.startswith("unix:"):
        return False
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(1)
        try:
            s.connect(server[len("unix:"):])
            return True
        except OSError:
            return False


def install_sound(yes):
    print("Installing the sound device (PulseAudio) runs:\n")
    if not apt_install(["--no-install-recommends", SOUND_PACKAGES], yes, "Run it?"):
        print("Not installed.")
        return 1
    start_sound()
    print("\nSound device: on. Programs play through the phone's speaker.")
    return 0


def apt_install(packages, yes, question):
    """Shows the apt-get commands, asks [question] (unless [yes]), runs
    them. False when the answer is no; a Failure when a command fails."""
    steps = apt_steps(packages)
    for step in steps:
        print(f"  {step}")
    print()
    if not yes and not ask(f"{question} [y/N] (--yes skips this question)"):
        return False
    run_steps(steps)
    return True


def apt_steps(packages):
    return ["apt-get update", "apt-get install -y " + " ".join(packages)]


def run_steps(steps):
    """Runs shell commands in turn; a Failure when one fails."""
    for step in steps:
        sys.stdout.flush()
        code = subprocess.run(["bash", "-c", step]).returncode
        if code != 0:
            raise Failure(f"'{step}' failed (exit {code})")


SCREEN_USAGE = ("usage: mynx screen [status] | pair [CODE [ADDRESS]] | connect [NAME] | disconnect"
                " | unpair NAME|all | place left|right|above|below | send [app] NAME | send tab [N|new] | send desktop"
                " | take [ID|NAME|all] | align [offset MM | scale X | reset]")
SCREEN_SIDES = ("left", "right", "above", "below")


def cmd_screen(args, as_json):
    sub = args[0] if args else "status"
    rest = args[1:]
    if sub == "status" and not rest:
        answer = request("screen-status")
        out(as_json, answer, screen_status_text(answer))
    elif sub == "pair" and not rest:
        return host_pairing(as_json)
    elif sub == "pair" and len(rest) <= 2:
        answer = request("screen-join", *rest)
        out(as_json, answer, f"Paired with {answer['paired']['name']}: this phone is its screen now.")
    elif sub == "connect" and len(rest) <= 1:
        answer = request("screen-connect", *rest)
        out(as_json, answer, f"Linked with {answer['connected']['name']}.")
    elif sub == "disconnect" and not rest:
        answer = request("screen-disconnect")
        out(as_json, answer, "Screen: disconnected" if answer["disconnected"] else "Screen: not linked")
    elif sub == "unpair" and rest:
        answer = request("screen-unpair", " ".join(rest))
        out(as_json, answer, f"Unpaired {', '.join(answer['unpaired'])} (pairing again needs a new code).")
    elif sub == "place" and len(rest) == 1 and rest[0] in SCREEN_SIDES:
        answer = request("screen-place", rest[0])
        side = rest[0] if rest[0] in ("above", "below") else f"{rest[0]} of"
        out(as_json, answer, f"Asked the host to put this phone {side} it." if answer["asked"]
            else f"The screen sits {side} this phone.")
    elif sub == "send" and rest and rest[0] == "tab" and len(rest) <= 2:
        which = rest[1] if len(rest) == 2 else this_tab()
        answer = request("screen-send", "tab", which)
        sent = answer["screen"]
        peer = (answer.get("connected") or {}).get("name", "the screen")
        out(as_json, answer, f"Sent {sent['title']} to {peer} (mynx screen take {sent['id']} takes it back).")
    elif sub == "send" and (len(rest) == 1 or (len(rest) == 2 and rest[0] == "app")):
        # `send desktop` is the desktop; `send app desktop` an app of that name.
        what = ["desktop"] if rest == ["desktop"] else ["app", rest[-1]]
        answer = request("screen-send", *what)
        sent = answer["screen"]
        peer = (answer.get("connected") or {}).get("name", "the screen")
        out(as_json, answer, f"Sent {sent['title']} to {peer} (mynx screen take {sent['id']} takes it back).")
    elif sub == "align" and (not rest or rest == ["reset"] or (len(rest) == 2 and rest[0] in ("offset", "scale"))):
        answer = request("screen-align", *rest)
        note = " (as the phones' dpi say)" if answer.get("default") else ""
        out(as_json, answer, f"{answer['phone']}: {answer['text']}{note}")
    elif sub == "take" and len(rest) <= 1:
        answer = request("screen-take", rest[0] if rest else "all")
        titles = ", ".join(t["title"] for t in answer["taken"])
        linked = answer.get("connected") or {}
        if linked.get("role") == "host":
            out(as_json, answer, f"Asked {linked['name']} to take back {titles}.")
        else:
            out(as_json, answer, f"Took back {titles}.")
    else:
        raise Usage(SCREEN_USAGE)
    return 0


def this_tab():
    """`mynx screen send tab` with no number: the tab this runs in."""
    shell = os.environ.get("MYNX_SHELL", "")
    if not shell:
        raise Usage("not run in a tab: give its number (mynx screen send tab N, 1 is the first) or new")
    return f"shell:{shell}"


def screen_status_text(answer):
    linked = answer["connected"]
    paired = answer["paired"]
    if linked:
        if linked["role"] == "screen":
            what = "a screen of this phone"
        else:
            what = "this phone is its screen"
        screen = linked.get("screen")
        size = f" ({screen['width']}x{screen['height']}, {screen['density']} dpi)" if screen else ""
        place = linked.get("place")
        where = ""
        if place in ("above", "below"):
            where = f", {place} it"
        elif place:
            where = f", on its {place}" if linked["role"] == "screen" else f", {place} of it"
        lines = [f"Screen: linked with {linked['name']}, {what}{size}{where}"]

        def listed(streams, flag):
            return ", ".join(f"{s['id']} {s['title']}" + (" (showing)" if s.get(flag) else "")
                             + (" (terminal)" if s.get("kind") == "terminal" else "") for s in streams)
        if answer.get("sent"):
            lines.append("Sent there: " + listed(answer["sent"], "watched"))
        if answer.get("shown"):
            lines.append(f"From {linked['name']}: " + listed(answer["shown"], "watching"))
        if answer.get("typing"):
            lines.append("Typing goes there (it was touched last)" if linked["role"] == "screen"
                         else f"Typing on {linked['name']} comes here")
    elif not paired:
        lines = ["Screen: not paired (mynx screen pair pairs another phone)"]
    elif answer["lastEnd"]:
        lines = [f"Screen: not linked ({answer['lastEnd']}; mynx screen connect links again)"]
    else:
        lines = ["Screen: not linked (mynx screen connect links again)"]
    if paired:
        lines.append("Paired: " + ", ".join(f"{p['name']} ({p['role']})" for p in paired))
    if answer["pairing"]:
        lines.append(f"Pairing: code {answer['pairing']}")
    if answer["listening"]:
        lines.append(f"Listening on port {answer['listening']}")
    elif answer["problem"]:
        lines.append(f"Not listening: {answer['problem']}")
    return "\n".join(lines)


def host_pairing(as_json):
    """Shows the code (a new one after each wrong try) until a phone pairs."""
    def show(line):
        if as_json:
            print(json.dumps(line), flush=True)
            return
        code = line["code"]
        plain = code.replace(" ", "")
        if line["wrong"]:
            print(f"A wrong code was tried ({line['wrong']} of 3). New code: {code} (mynx screen pair {plain})", flush=True)
            return
        print(f"Pairing code: {code}\n"
              "On the other phone (mynx dev or mynx, on the same Wi-Fi), run:\n"
              f"  mynx screen pair {plain}", flush=True)
        if line["addresses"]:
            print(f"If it doesn't find this phone: mynx screen pair {plain} {line['addresses'][0]}", flush=True)
        print("Waiting (Ctrl+C stops)…", flush=True)
    answer = request("screen-pair", on_line=show)
    if "paired" not in answer:
        out(as_json, answer, "Pairing stopped.")
        return 1
    out(as_json, answer, f"Paired with {answer['paired']['name']}: it's this phone's screen now.")
    return 0


DESKTOP_USAGE = "usage: mynx desktop [status] | open | start | stop | install [--yes]"
DESKTOP_SESSIONS = {"xfce": "XFCE", "none": "the X server alone"}


def cmd_desktop(args, as_json):
    sub = args[0] if args else "status"
    if sub == "install" and args[1:] in ([], ["--yes"]) and not as_json:
        return install_desktop("--yes" in args)
    if len(args) > 1 or sub not in ("status", "open", "start", "stop"):
        raise Usage(DESKTOP_USAGE)
    answer = request("desktop-" + sub)
    session = DESKTOP_SESSIONS.get(answer["session"], answer["session"])
    where = f"DISPLAY={answer['display']} ({session})"
    if sub == "start":
        wait_for_x_server(answer)
        text = f"Desktop: {'started' if answer['started'] else 'already running'} on {where}"
    elif sub == "stop":
        text = "Desktop: stopped" if answer["stopped"] else "Desktop: not running"
    elif sub == "open":
        text = (f"Desktop: opened, running on {where}" if answer["running"]
                else "Desktop: opened (it starts if it isn't running)")
    elif answer["running"] and answer["session"] != "none" and not answer["sessionRunning"]:
        ended = (f"the {session} session ended, starting it again" if answer.get("restarting")
                 else f"{answer['gaveUp']} (mynx desktop start starts it again)" if answer.get("gaveUp")
                 else f"the {session} session has ended (mynx desktop start starts it again)")
        text = f"Desktop: running on DISPLAY={answer['display']}; {ended}"
    elif answer["running"]:
        text = f"Desktop: running on {where}"
    elif answer.get("restarting"):
        text = "Desktop: stopped by itself, starting it again"
    elif answer.get("gaveUp"):
        text = f"Desktop: not running: {answer['gaveUp']} (mynx desktop start starts it)"
    elif answer["problem"]:
        text = f"Desktop: not running: {answer['problem']}"
    else:
        text = "Desktop: not running (mynx desktop start starts it)"
    out(as_json, answer, text)
    return 0


def install_desktop(yes):
    """Installs the packages the app says the `desktop` setting's session
    lacks, without their recommends (xfce4's would bring Xorg's server)."""
    answer = request("desktop-status")
    session = DESKTOP_SESSIONS.get(answer["session"], answer["session"])
    packages = answer.get("install") or []
    if not packages:
        print(f"Desktop: everything it needs ({session}) is installed")
        return 0
    print(f"Installing what the desktop ({session}) needs runs:\n")
    if not apt_install(["--no-install-recommends", *packages], yes, "Run it?"):
        print("Not installed.")
        return 1
    print("\nDesktop: installed. mynx desktop start starts it, as opening the desktop does.")
    return 0


def wait_for_x_server(answer):
    """Returns once the X server takes connections on its socket."""
    deadline = time.monotonic() + 4 * float(os.environ.get("MYNX_TIMEOUT", "5"))
    while time.monotonic() < deadline:
        if server_answers("unix:" + answer["socket"]):
            return
        time.sleep(0.1)
    raise Failure(f"the X server didn't start: see {answer['log']}")


ANDROID_SDK_USAGE = "usage: mynx android-sdk [status] | install [--yes]"


def cmd_android_sdk(args, as_json):
    sub = args[0] if args else "status"
    if sub == "status" and len(args) <= 1:
        status = androidsdk.status(androidsdk.folder(os.path.expanduser("~")))
        out(as_json, dict(ok=True, **status), android_sdk_summary(status))
        return 0
    if sub == "install" and args[1:] in ([], ["--yes"]) and not as_json:
        return install_android_sdk("--yes" in args)
    raise Usage(ANDROID_SDK_USAGE)


def android_sdk_summary(status):
    head = "ready" if status["ready"] else "not set up (mynx android-sdk install sets it up)"
    lines = [f"Android SDK: {head}"]
    lines += [f"  {tool:<11}  {'installed' if there else 'not installed'}" for tool, there in status["tools"].items()]
    lines += [f"  {name:<11}  {path or 'not downloaded'}" for name, path in status["files"].items()]
    return "\n".join(lines)


def install_android_sdk(yes):
    sdk = androidsdk.folder(os.path.expanduser("~"))
    status = androidsdk.status(sdk)
    if status["ready"]:
        print(android_sdk_summary(status))
        return 0
    packages = androidsdk.missing_packages(status)
    downloads = [d for d in androidsdk.FILES if not status["files"][d.name]]
    print("Setting up the Android SDK (for building Android apps here):\n")
    if packages:
        print("Installs Debian's build tools:")
        for step in apt_steps(packages):
            print(f"  {step}")
    if downloads:
        print(f"Downloads Google's into {sdk}:")
        for d in downloads:
            size = f"out of a {size_text(d.size)} zip" if d.member else size_text(d.size)
            print(f"  {d.name} ({size}) from {d.url}")
    print()
    if not yes and not ask("Set it up? [y/N] (--yes skips this question)"):
        print("Nothing was changed.")
        return 1
    if packages:
        run_steps(apt_steps(packages))
    sys.stdout.flush()
    for d in downloads:
        show = file_progress(d.name)
        try:
            androidsdk.fetch(d, sdk, progress=show)
        except (OSError, ValueError) as e:
            raise Failure(str(e)) from None
        finally:
            print(file=sys.stderr)
    print("\n" + android_sdk_summary(androidsdk.status(sdk)))
    print("\nBuilding an app: \"Building an Android app\" in /opt/mynx/docs/apps.md.")
    return 0


def file_progress(name):
    """Prints a download's progress on one line (a terminal), or once."""
    tty = sys.stderr.isatty()
    started = False

    def show(done, total):
        nonlocal started
        if tty:
            print(f"\rDownloading {name}… {done * 100 // total}% of {size_text(total)}   ",
                  end="", file=sys.stderr, flush=True)
        elif not started:
            print(f"Downloading {name}…", end="", file=sys.stderr, flush=True)
        started = True

    return show


# The app answers it in every build after 0.4.0 (up to it, debug builds only).
def cmd_install_apk(args, as_json):
    if len(args) != 1:
        raise Usage("usage: mynx install-apk FILE")
    answer = request("install-apk", os.path.abspath(args[0]))
    out(as_json, answer, "Installer opened on the phone.")
    return 0


UPDATE_USAGE = "usage: mynx update [--check] [--yes]"


def cmd_update(args, as_json):
    """The app checks and downloads (so a broken Debian can't stop the
    update that fixes it); this shows what it found and asks."""
    if any(a not in ("--check", "--yes") for a in args):
        raise Usage(UPDATE_USAGE)
    check_only, yes = "--check" in args, "--yes" in args
    if as_json and not (check_only or yes):
        raise Usage("mynx update --json needs --check or --yes (it can't ask)")
    found = request("update-check")
    if check_only or not found.get("available"):
        if found.get("available"):
            text = f"{APP_NAME} {found['latest']} is available (you have {found['current']})."
        else:
            text = f"{APP_NAME} {found['current']} is up to date."
        out(as_json, found, text)
        return 0
    version = found["latest"]
    if not as_json:
        print(f"{APP_NAME} {version} is available (you have {found['current']}).")
        published = found.get("published")
        when = time.strftime(" on %Y-%m-%d", time.localtime(published / 1000)) if published else ""
        print(f"Released{when}; the download is {size_text(found['size'])}.\n")
        lines = notes.format_notes(found.get("notes") or "", notes_width())
        if lines:
            print("\n".join(lines) + "\n")
        if not yes and not ask("Download and install it? [y/N]"):
            print("Nothing was changed.")
            return 0
    answer = request("update-install", version, on_line=None if as_json else download_progress())
    if not as_json:
        print(file=sys.stderr)
    out(as_json, answer, "Android's installer is open: tap Update. The app closes while it "
                         "updates; open it again afterwards and your tabs come back.")
    return 0


def download_progress():
    """Prints the download's progress on one line (a terminal), or once."""
    tty = sys.stderr.isatty()
    started = False

    def show(line):
        nonlocal started
        bytes_, total = line.get("bytes", 0), line.get("total")
        if tty:
            part = f" {bytes_ * 100 // total}% of {size_text(total)}" if total else f" {size_text(bytes_)}"
            print(f"\rDownloading…{part}   ", end="", file=sys.stderr, flush=True)
        elif not started:
            print("Downloading…", end="", file=sys.stderr, flush=True)
        started = True

    return show


def cmd_undo(args, as_json):
    if args == ["--list"]:
        answer = request("undo-list")
        keeps = f"keeps {answer['keep']}: undo-keep"
        lines = [f"{i}. {s['reason']}  ({time.strftime('%H:%M', time.localtime(s['time'] / 1000))})"
                 for i, s in enumerate(answer["steps"], 1)]
        text = "\n".join(lines + [f"mynx undo takes back 1. ({keeps})"]) if lines else f"Nothing to undo ({keeps})"
        out(as_json, answer, text)
        return 0
    if args:
        raise Usage("usage: mynx undo [--list]")
    answer = request("undo")
    if answer["undone"] is None:
        out(as_json, answer, "Nothing to undo")
        return 1
    out(as_json, answer, f"Undid: {answer['undone']}")
    return 0


def cmd_edit(args, as_json):
    from . import editors
    return editors.main(args)


def cmd_notify(args, as_json):
    if_away = "--if-away" in args
    words = [a.replace("\n", " ") for a in args if a != "--if-away"]
    if not words:
        raise Usage("usage: mynx notify [--if-away] TITLE [TEXT]")
    answer = request("notify", words[0], " ".join(words[1:]), *notify_options(if_away))
    if answer["shown"]:
        out(as_json, answer, "Notification shown")
        return 0
    out(as_json, answer, f"Not shown: {answer['reason']}")
    return 1


def notify_options(if_away):
    """The tab the notification comes from, so tapping it opens that tab."""
    shell = os.environ.get("MYNX_SHELL", "")
    return ([f"shell={shell}"] if shell.isdigit() else []) + (["if-away"] if if_away else [])


def cmd_hook(args, as_json):
    """The agents' hooks call this with the event as JSON on stdin.

    Never fails and prints nothing (Gemini CLI: `{}`): Claude Code and
    Codex treat exit code 2 (Codex: any stderr) from a Stop hook as
    "keep working", and Gemini CLI wants JSON on stdout.
    """
    if len(args) != 1 or args[0] not in agents.AGENTS:
        raise Usage("usage: mynx hook claude|codex|gemini (reads the hook's JSON on stdin)")
    agent = agents.AGENTS[args[0]]
    try:
        # A chat is on screen in the app already; its own hooks mustn't notify.
        if not os.environ.get("MYNX_CHAT"):
            agent_hook(agent, json.load(sys.stdin))
    except Exception:
        pass
    if agent.name == "gemini":
        print("{}")
    return 0


def agent_hook(agent, event):
    session = "".join(c for c in str(event.get("session_id") or "default") if c.isalnum() or c in "-_")
    turns = os.path.join(tempfile.gettempdir(), "mynx-agent-turns")
    started = os.path.join(turns, f"{agent.name}-{session}")
    kind = agent.events.get(event.get("hook_event_name"))
    options = notify_options(if_away=True) + ["agent"]
    if kind == "start":
        os.makedirs(turns, exist_ok=True)
        with open(started, "w") as f:
            f.write(f"{time.time()}\n")
    elif kind == "stop":
        try:
            with open(started) as f:
                took = int(time.time() - float(f.read()))
        except (OSError, ValueError):
            return  # hooks set up mid-turn: no start time, nothing to measure
        os.remove(started)
        folder = os.path.basename(str(event.get("cwd") or "").rstrip("/"))
        text = f"Your turn ({folder})" if folder else "Your turn"
        request("notify", agent.title, text, *options, f"took={took}")
    elif kind == "attention":
        if event.get("tool_name"):
            text = f"Wants to run {event['tool_name']}"
        else:
            text = str(event.get("message") or "Needs your input").replace("\n", " ")
        request("notify", agent.title, text, *options)


AGENT_USAGE = ("usage: mynx agent [list] | start [NAME [ARGS...]] | install [NAME] [--yes] [--notify|--no-notify] [--sandbox-off|--sandbox-on]"
               " | notify NAME on|off")


def cmd_agent(args, as_json):
    sub = args[0] if args else "list"
    if sub == "list" and args[1:] == ["--tsv"]:
        for s in (agents.status(a) for a in agents.AGENTS.values()):
            print(f"{s['name']}\t{s['title']}\t{'installed' if s['installed'] else ''}")
        return 0
    if sub == "start":
        if len(args) == 1:
            return pick_agent("Start an AI agent:", start_agent)
        if args[1] in agents.AGENTS:
            return start_agent(agents.AGENTS[args[1]], args[2:])
    if sub == "list" and len(args) <= 1:
        found = [agents.status(a) for a in agents.AGENTS.values()]
        lines = [f"{s['name']:<7} {s['title']:<12} {'installed' if s['installed'] else 'not installed':<14} "
                 f"notifications {'on' if s['notify'] else 'off'}" for s in found]
        out(as_json, {"ok": True, "agents": found}, "\n".join(lines))
        return 0
    if sub == "notify" and len(args) == 3 and args[1] in agents.AGENTS and args[2] in ("on", "off"):
        agent = agents.AGENTS[args[1]]
        agents.set_notify(agent, args[2] == "on")
        where = f" (hooks in {agent.config})" if args[2] == "on" else ""
        out(as_json, {"ok": True, "name": agent.name, "notify": args[2] == "on"},
            f"{agent.title} notifications: {args[2]}{where}")
        return 0
    if sub == "install":
        flags = {"--yes", "--notify", "--no-notify", "--sandbox-off", "--sandbox-on"}
        names = [a for a in args[1:] if a not in flags]
        if (len(names) > 1 or (names and names[0] not in agents.AGENTS)
                or {"--notify", "--no-notify"} <= set(args) or {"--sandbox-off", "--sandbox-on"} <= set(args)):
            raise Usage(AGENT_USAGE)
        notify = True if "--notify" in args else False if "--no-notify" in args else None
        sandbox_off = True if "--sandbox-off" in args else False if "--sandbox-on" in args else None
        if names:
            return install_agent(agents.AGENTS[names[0]], "--yes" in args, notify, sandbox_off=sandbox_off)
        return pick_and_install()
    raise Usage(AGENT_USAGE)


def ask(question):
    """A yes/no answer from stdin; no answer (EOF) means no."""
    print(question, end=" ", flush=True)
    answer = sys.stdin.readline()
    if not answer:
        print()
    return answer.strip().lower() in ("y", "yes")


def node_major():
    try:
        run = subprocess.run(["node", "--version"], capture_output=True, text=True)
        return int(run.stdout.strip().lstrip("v").split(".")[0])
    except (OSError, ValueError):
        return None


def agent_binary(agent):
    found = shutil.which(agent.command)
    local = os.path.expanduser(f"~/.local/bin/{agent.command}")
    return found or (local if os.access(local, os.X_OK) else None)


def start_agent(agent, args=()):
    """Runs [agent] with [args] in this terminal; offers to install it first
    if it's missing."""
    if not agent_binary(agent):
        print(f"{agent.title} isn't installed yet.\n")
        code = install_agent(agent, yes=False, notify=None, then="")
        if code != 0:
            return code
        print(f"Start {agent.title} now? [Y/n]", end=" ", flush=True)
        if sys.stdin.readline().strip().lower() in ("n", "no"):
            return 0
    binary = agent_binary(agent)
    if not binary:
        raise Failure(f"can't find {agent.command} after installing it; open a new tab and run {agent.command}")
    get_what_it_needs(agent)
    args, extra = agents.launch(agent, list(args), os.environ, read_file("~/.claude/settings.json"),
                                claude_socket() if agent.name == "claude" else None)
    argv = [agent.command] + args
    env = {**os.environ, **extra}
    sys.stdout.flush()
    bar_file = os.environ.get("MYNX_KEYBAR_FILE")
    if not bar_file:
        os.execve(binary, argv, env)
    # Like the keybar command: the agent's bar (else the generic one) while
    # it runs, then the bar from before.
    try:
        with open(bar_file) as f:
            before = f.read()
    except OSError:
        before = ""
    write_quietly(bar_file, f"{agent.name},agent")
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is for the agent
    try:
        return subprocess.run(argv, executable=binary, env=env).returncode
    finally:
        write_quietly(bar_file, before)


def read_file(path):
    try:
        with open(os.path.expanduser(path)) as f:
            return f.read()
    except OSError:
        return None


def claude_socket():
    """A socket path for this Claude Code session, in a private folder
    cleared of those whose session is gone. Named after this process,
    which lives as long as the session (or becomes it)."""
    folder = os.path.expanduser(agents.SOCKETS)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    for name in agents.stale_sockets(os.listdir(folder), alive=pid_alive):
        with contextlib.suppress(OSError):
            os.remove(os.path.join(folder, name))
    return os.path.join(folder, f"{os.getpid()}-{int(time.time())}.sock")


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass  # someone else's
    return True


def write_quietly(path, text):
    try:
        with open(path, "w") as f:
            f.write(text)
    except OSError:
        pass


def folder_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass  # removed while we looked
    return total


@contextlib.contextmanager
def watch_download(agent, every=0.5):
    """Shows how much of [agent]'s silent download has arrived."""
    if not agent.downloads:
        yield
        return
    folder = os.path.expanduser(agent.downloads)
    done = threading.Event()

    def watch():
        before, showing = folder_size(folder), False
        while not done.wait(every):
            size = folder_size(folder)
            text, showing = agents.download_progress(agent.title, before, size, showing)
            before = size
            if text:
                sys.stdout.write(text)
                sys.stdout.flush()
        if showing:
            sys.stdout.write("\r\x1b[K")
            sys.stdout.flush()

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def get_what_it_needs(agent):
    """Offers to install what an installed [agent] needs but is missing
    (e.g. ps for Codex, on Debians from before the image had it)."""
    steps = agents.missing_steps(agent, ps=bool(shutil.which("ps")))
    if not steps:
        return
    missing = [c for c in agent.needs if not shutil.which(c)]
    print(f"{agent.title} needs {', '.join(missing)}, which isn't installed. Installing it runs:\n")
    for step in steps:
        print(f"  {step}")
    print()
    if not ask("Run it? [y/N]"):
        return
    for step in steps:
        sys.stdout.flush()
        code = subprocess.run(["bash", "-o", "pipefail", "-c", step]).returncode
        if code != 0:
            raise Failure(f"'{step}' failed (exit {code})")
    print()


SANDBOX_NOTE = """\
{title} can only run commands here with its sandbox
turned off.

The sandbox stops the commands {title} runs from
changing files outside your project folder or using
the network. It needs Linux features that proot
doesn't have, so with it on, every command {title}
tries fails. With it off, its commands can change
anything in this Debian, like programs you run
yourself, but not the rest of the phone.
"""


def ask_sandbox(agent):
    """Whether to turn off [agent]'s sandbox (True), keep it (False), or
    not install it at all (None)."""
    print(SANDBOX_NOTE.format(title=agent.title))
    if ask(f"Turn {agent.title}'s sandbox off? [y/N]"):
        print()
        return True
    if ask(f"Install {agent.title} anyway, with its sandbox on? It won't be able to run commands. [y/N]"):
        print()
        return False
    return None


def install_agent(agent, yes, notify, then=None, sandbox_off=None):
    if agent.sandbox and sandbox_off is None:
        sandbox_off = ask_sandbox(agent)
        if sandbox_off is None:
            print("Not installed.")
            return 1
    steps = agents.install_steps(agent, curl=bool(shutil.which("curl")), node=node_major(),
                                 ps=bool(shutil.which("ps")))
    print(f"Installing {agent.title} with its official installer runs:\n")
    for step in steps:
        print(f"  {step}")
    print()
    if not yes and not ask("Run it? [y/N] (--yes skips this question)"):
        print("Not installed.")
        return 1
    for step in steps:
        sys.stdout.flush()
        # pipefail: a failed download in "curl … | bash" must fail the step
        with watch_download(agent):
            code = subprocess.run(["bash", "-o", "pipefail", "-c", step],
                                  env={**os.environ, **agent.installer_env}).returncode
        if code != 0:
            raise Failure(f"'{step}' failed (exit {code}); nothing else was run")
    print()
    if agent.sandbox and sandbox_off:
        agents.turn_sandbox_off(agent)
        print(f'Sandbox: off ({agents.SANDBOX_OFF} in {agent.sandbox})')
    elif agent.sandbox:
        print(f"Sandbox: on, so {agent.title} can't run commands here. To turn it off, put\n"
              f"{agents.SANDBOX_OFF} at the top of {agent.sandbox}")
    if notify is None:
        notify = ask(f"Also set up notifications for {agent.title} (when it finishes or needs you)? [y/N]")
    if notify:
        agents.set_notify(agent, True)
        print(f"Notifications: on (mynx agent notify {agent.name} off turns them off)")
    else:
        print(f"Notifications: off (mynx agent notify {agent.name} on turns them on)")
    print(then if then is not None else f"\nStart it with: {agent.command}  (sign in with your own account)")
    return 0


def pick_agent(heading, action):
    """A numbered list of the agents; runs [action] on the one picked."""
    found = list(agents.AGENTS.values())
    print(f"{heading}\n")
    for i, agent in enumerate(found, 1):
        status = "installed" if agents.status(agent)["installed"] else ""
        print(f"  {i}) {agent.title:<12} {status}".rstrip())
    print()
    print(f"Number (1-{len(found)}, Enter to go back):", end=" ", flush=True)
    choice = sys.stdin.readline().strip()
    if not choice.isdigit() or not 1 <= int(choice) <= len(found):
        return 0
    return action(found[int(choice) - 1])


def pick_and_install():
    def install(agent):
        try:
            code = install_agent(agent, yes=False, notify=None)
        except Failure as e:
            print(f"mynx: {e}", file=sys.stderr)
            code = 2
        print("\nPress Enter to go back.", end=" ", flush=True)
        sys.stdin.readline()
        return code
    return pick_agent("Install an AI agent:", install)


def cmd_welcome(args, as_json):
    path = os.path.join(TOOLS, "welcome.txt")
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        raise Failure(f"no {path}")
    if as_json:
        out(True, {"ok": True, "text": text}, None)
    else:
        print(text, end="")
    return 0


APP_NAME = "mynx"

# What the app ships that others wrote. Licence texts are in
# /opt/mynx/licenses/; proot's GPL needs its source linked.
APP_LICENSE = "MIT"
APP_SOURCE = "https://github.com/est4s/mynx"

COMPONENTS = [
    {"name": "proot", "version": "v5.1.107.96", "license": "GPL-2.0-or-later",
     "source": "https://github.com/termux/proot",
     "note": "Termux's fork of PRoot, which runs Debian. The app runs it as a separate "
             "program (libproot.so, libproot-loader.so), built from the tagged "
             "source with one line added so it compiles (#include <string.h> in "
             "src/extension/ashmem_memfd/ashmem_memfd.c), and the app's own extensions, "
             "mynx_serial for USB serial ports and mynx_links for hard links in folder "
             "listings, with the lines that build and turn them on; their source: https://github.com/est4s/mynx/tree/main/proot"},
    {"name": "talloc", "version": "2.5.0", "license": "LGPL-3.0-or-later",
     "source": "https://www.samba.org/ftp/talloc/talloc-2.5.0.tar.gz",
     "note": "Samba's memory allocator, linked into proot statically, with its "
             "libreplace."},
    {"name": "Termux:X11", "version": "24ce207", "license": "GPL-3.0",
     "source": "https://github.com/termux/termux-x11",
     "note": "The X server behind desktop mode. The app runs it as a separate "
             "program (libXlorie.so, and termux-x11.jar with only its CmdEntryPoint), "
             "built from that commit with the app's patch, which loads it from the "
             "app and keeps it to this phone; the patch: "
             "https://github.com/est4s/mynx/tree/main/x11. Each release's exact "
             "source, patch, build script and libraries included, is "
             "mynx-VERSION-x11-source.tar.xz on its page: "
             "https://github.com/est4s/mynx/releases"},
    {"name": "X.Org X server and libraries", "version": "21.1.26", "license": "X11-libraries",
     "source": "https://gitlab.freedesktop.org/xorg/xserver",
     "note": "Built into libXlorie.so at the commits Termux:X11 pins: the X server, "
             "xorgproto, xtrans, libX11 (parts), libxkbfile, xkbcomp, libXau, libXdmcp, "
             "libXfont2, libfontenc, libxshmfence, libxcvt (all from "
             "https://gitlab.freedesktop.org/xorg), pixman, libtirpc, libepoxy and "
             "libandroid-shmem. MIT/X11-style licences, libtirpc's and "
             "libandroid-shmem's BSD-3-Clause; each one's notices are in the "
             "X11-libraries text below."},
    {"name": "Termux terminal-emulator and terminal-view", "version": "v0.118.3",
     "license": "Apache-2.0", "source": "https://github.com/termux/termux-app",
     "note": "The terminal on screen (from termux-app, libraries only)."},
    {"name": "JetBrains Mono Nerd Font", "version": "v3.5.1", "license": "OFL-1.1",
     "source": "https://github.com/ryanoasis/nerd-fonts",
     "note": "The terminal font: JetBrains Mono "
             "(https://github.com/JetBrains/JetBrainsMono) patched by Nerd Fonts."},
    {"name": "Pixelify Sans", "version": "1.000", "license": "OFL-1.1",
     "source": "https://github.com/google/fonts",
     "note": "The touch screens' headings and buttons: Pixelify Sans "
             "(https://github.com/eifetx/Pixelify-Sans), from Google Fonts at commit "
             "8b0a1d0. Its copyright is in the OFL-1.1-pixelify-sans text below."},
    {"name": "usb-serial-for-android", "version": "3.11.0", "license": "MIT",
     "source": "https://github.com/mik3y/usb-serial-for-android",
     "note": "The USB serial drivers (CDC ACM, CH34x, CP210x, FTDI, PL2303) behind "
             "/dev/serial. Its licence and copyright are the last text below."},
    {"name": "Debian", "version": "13 (trixie)", "license": "many (see each package)",
     "source": "https://sources.debian.org",
     "note": "The Linux system in the terminal, with PulseAudio, Python, nnn, "
             "starship and the other packages in it. Each package's licence is in "
             "/usr/share/doc/PACKAGE/copyright; apt source PACKAGE fetches its source."},
]

# The licence files in /opt/mynx/licenses/, in the order they're shown:
# the app's own first.
LICENSE_FILES = ["MIT", "GPL-2.0", "LGPL-3.0", "GPL-3.0", "Apache-2.0", "OFL-1.1", "OFL-1.1-pixelify-sans",
                 "MIT-usb-serial-for-android", "X11-libraries"]


def wrap(text, indent="  ", width=56):
    import textwrap
    return textwrap.fill(text, width=width, initial_indent=indent, subsequent_indent=indent,
                         break_long_words=False, break_on_hyphens=False)


def version_parts(version):
    """The build number and version name in the tools' `.version`
    (`BUILD-INSTALLTIME-NAME`; apps before 10.4 wrote no name)."""
    if not version:
        return None, None
    parts = version.split("-", 2)
    return parts[0], parts[2] if len(parts) == 3 and parts[2] else None


def about_text(version):
    build, name = version_parts(version)
    heading = (f"version {name} (build {build})" if name else
               f"build {build}" if build else "version unknown")
    lines = [APP_NAME, heading, "",
             "A Debian terminal for Android.", "",
             wrap("Free software under the MIT License (its text is "
                  "first below). Source:", ""), APP_SOURCE, "",
             "Made with:", ""]
    for c in COMPONENTS:
        source = f"  Source: {c['source']}"
        lines += [f"{c['name']} {c['version']}", f"  License: {c['license']}",
                  *([source] if len(source) <= 56 else ["  Source:", f"  {c['source']}"]),
                  wrap(c["note"]), ""]
    lines += [wrap("LGPL-3.0 is GPL-3.0 plus extra permissions, so both texts are "
                   "below. The full licence texts are also in /opt/mynx/licenses/.", ""), ""]
    for name in LICENSE_FILES:
        try:
            with open(os.path.join(TOOLS, "licenses", name + ".txt")) as f:
                body = f.read()
        except OSError:
            continue
        lines += ["=" * 56, name, "=" * 56, "", body.rstrip("\n"), ""]
    return "\n".join(lines) + "\n"


def cmd_about(args, as_json):
    try:
        version = tools_version()
    except Failure:
        version = None
    if as_json:
        build, name = version_parts(version)
        out(True, {"ok": True, "name": APP_NAME, "version": version,
                   "version_name": name, "build": build,
                   "license": APP_LICENSE, "source": APP_SOURCE,
                   "components": COMPONENTS}, None)
        return 0
    page(about_text(version))
    return 0


def page(text, *less_options):
    """Text through `less` on a terminal, else printed. Under the pager
    key bar: the menu's would stay up, and its Back (h) is less's help.
    Not for -F, where a short text just prints."""
    if sys.stdout.isatty() and shutil.which("less"):
        bar = ["keybar", "pager,shell"] if shutil.which("keybar") and "-FX" not in less_options else []
        subprocess.run([*bar, "less", *less_options], input=text, text=True)
    else:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except BrokenPipeError:  # mynx about | head
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


NOTES_USAGE = "usage: mynx notes [all] | new | seen"


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "mynx")


def notes_width():
    return min(shutil.get_terminal_size((56, 24)).columns, 80)


def cmd_notes(args, as_json):
    """Release notes bundled by CI. `new` shows the ones since the
    version last marked `seen`: the shell runs both after an update."""
    what = args[0] if args else "all"
    if len(args) > 1 or what not in ("all", "new", "seen"):
        raise Usage(NOTES_USAGE)
    seen_file = os.path.join(state_dir(), "notes-seen")
    current = None if what == "all" else version_parts(tools_version())[1]
    if what == "seen":
        os.makedirs(state_dir(), exist_ok=True)
        with open(seen_file, "w") as f:
            f.write(f"{current or ''}\n")
        out(as_json, {"ok": True, "seen": current}, None)
        return 0
    path = os.path.join(TOOLS, "release-notes.json")
    try:
        with open(path) as f:
            releases = json.load(f)
    except (OSError, ValueError):
        raise Failure(f"no release notes in {path}")
    if what == "all":
        if as_json:
            out(True, {"ok": True, "releases": releases}, None)
        else:
            page(notes.render(releases, notes_width(), APP_NAME))
        return 0
    try:
        seen = read(seen_file) or None
    except OSError:
        seen = None
    # A new Debian (the menu never ran) gets the welcome page instead.
    first = seen is None and not os.path.exists(os.path.join(state_dir(), "menu"))
    new = [] if first else notes.newer(releases, seen, current)
    if as_json:
        out(True, {"ok": True, "current": current, "seen": seen, "releases": new}, None)
    elif new:
        # -F: a short page just prints, -X: and stays on screen.
        page(f"What's new in {APP_NAME}\n\n" + notes.render(new, notes_width(), APP_NAME), "-FX")
    return 0


REPORT_USAGE = "usage: mynx report [TEXT] [--no-crash]  (--json needs TEXT)"
ISSUES_URL = APP_SOURCE + "/issues/new"
# Longer links get cut off by browsers or refused by GitHub.
MAX_REPORT_URL = 8000
CUT_NOTE = "… (cut to fit the link)"
# GitHub's limit for an issue's body is 65536 characters.
MAX_REPORT_BODY = 60000
REPORT_REPO = APP_SOURCE.split("://")[1]
REPORT_MARK = "<!-- mynx report -->"


def cmd_report(args, as_json):
    no_crash = "--no-crash" in args
    words = [a for a in args if a != "--no-crash"]
    if any(w.startswith("--") for w in words) or (as_json and not words):
        raise Usage(REPORT_USAGE)
    what = " ".join(words).strip()
    if not what:
        what = ask_what_went_wrong()
    if not what:
        raise Failure("nothing to report")
    try:
        info = request("report-info")
    except Failure:
        info = {}
    crash = None if no_crash else info.get("crash")
    title = report_title(what)
    details, url = report_link(title, what, report_details(info), crash, info.get("crash_time"))
    if as_json:
        out(True, {"ok": True, "title": title, "what": what, "details": details, "url": url}, None)
        return 0
    login = gh_login()
    if login:
        details = with_crash(report_details(info), crash, info.get("crash_time"),
                             lambda text: len(report_body(what, text)) <= MAX_REPORT_BODY)
    print(f"\nWhat happened:\n{what}\n\n{details}\n")
    if login:
        print(wrap(f"This sends it as a new issue on GitHub ({REPORT_REPO}) as @{login}, "
                   "signed in with gh. Anyone can read it there.", ""))
        if not ask("Send it? [y/N]"):
            print("Nothing was sent.")
            return 0
        sent = subprocess.run(["gh", "issue", "create", "--repo", REPORT_REPO.split("/", 1)[1],
                               "--title", title, "--body-file", "-"],
                              input=report_body(what, details), capture_output=True, text=True)
        if sent.returncode == 0:
            print("Sent: " + sent.stdout.strip())
            return 0
        print("gh couldn't send it: " + (sent.stderr.strip() or f"exit {sent.returncode}"))
        if not ask("Open it in the browser instead? [y/N]"):
            print("Nothing was sent.")
            return 0
    else:
        print(wrap(f"This opens a new issue on GitHub ({REPORT_REPO}) in the "
                   "phone's browser, filled in with the report above. Nothing is sent until "
                   "you submit it there, with your own GitHub account.", ""))
        if not ask("Open it? [y/N]"):
            print("Nothing was sent.")
            return 0
    request("open-url", url)
    print("Opened in the phone's browser.")
    return 0


def gh_login():
    """The GitHub account gh is signed in to, or None (no gh, signed out, offline)."""
    if not shutil.which("gh"):
        return None
    try:
        run = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True,
                             timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return run.stdout.strip() if run.returncode == 0 and run.stdout.strip() else None


GITHUB_USAGE = "usage: mynx github [status] [--yes]  (--json with status)"
GITHUB_PACKAGES = ("git", "gh")
GH_LOGIN = ["gh", "auth", "login", "--web", "--hostname", "github.com", "--git-protocol", "https"]
GH_CODE = re.compile(r"one-time code: (\S+)\s")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def cmd_github(args, as_json):
    if args == ["status"]:
        status = github_status()
        out(as_json, dict(ok=True, **status), github_summary(status))
        return 0
    if as_json or any(a != "--yes" for a in args):
        raise Usage(GITHUB_USAGE)
    yes = "--yes" in args
    missing = [p for p in GITHUB_PACKAGES if not shutil.which(p)]
    if missing:
        print(f"Setting up GitHub needs {' and '.join(missing)}, which "
              f"{'isn' if len(missing) == 1 else 'aren'}'t installed. Installing "
              f"{'it' if len(missing) == 1 else 'them'} runs:\n")
        if not apt_install(missing, yes, f"Install {'it' if len(missing) == 1 else 'them'}?"):
            print("Nothing was installed.")
            return 1
        print()
    login = gh_login()
    if not login or (not yes and ask(f"Signed in to GitHub as @{login}. Switch to another account? [y/N]")):
        gh_sign_in()
    user = gh_user()
    if not user:
        raise Failure("can't read the GitHub account (gh api user failed)")
    email = f"{user['id']}+{user['login']}@users.noreply.github.com"
    set_git_identity(user.get("name") or user["login"], email, yes)
    # git push over HTTPS then signs in with gh's login.
    subprocess.run(["gh", "auth", "setup-git"], capture_output=True)
    status = github_status(login=user["login"])
    print("\n" + github_summary(status))
    if status["email"] == email:
        print("\n" + wrap("The email is GitHub's noreply address for the account, so "
                          "yours stays out of commits. git push uses gh's sign-in.", ""))
    return 0


def github_status(login=None):
    gh, git = bool(shutil.which("gh")), bool(shutil.which("git"))
    return {"gh": gh, "git": git, "login": login or (gh_login() if gh else None),
            "name": git_config("user.name") if git else None,
            "email": git_config("user.email") if git else None}


def github_summary(status):
    account = (f"signed in as @{status['login']}" if status["login"] else
               "not signed in (mynx github signs in)" if status["gh"] else
               "gh isn't installed (mynx github sets it up)")
    unset = "(not set)" if status["git"] else "(git isn't installed)"
    return (f"GitHub     {account}\ngit name   {status['name'] or unset}\n"
            f"git email  {status['email'] or unset}")


def git_config(key):
    run = subprocess.run(["git", "config", "--global", key], capture_output=True, text=True)
    return run.stdout.strip() or None


def set_git_identity(name, email, yes):
    old_name, old_email = git_config("user.name"), git_config("user.email")
    if (old_name, old_email) == (name, email):
        return
    if (old_name or old_email) and not yes:
        print(wrap(f"git commits are signed {old_name or '(no name)'} <{old_email or 'no email'}>.", ""))
        if not ask(f"Change them to {name} <{email}>? [y/N]"):
            return
    for key, value in (("user.name", name), ("user.email", email)):
        subprocess.run(["git", "config", "--global", key, value], check=True)


def gh_user():
    """gh's account: its id, login and name, or None."""
    try:
        run = subprocess.run(["gh", "api", "user"], capture_output=True, text=True, timeout=20)
        return json.loads(run.stdout) if run.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def gh_sign_in():
    """gh auth login in the browser. gh runs on a terminal of its own, so
    the one-time code it prints can be copied to the clipboard."""
    print("Signing in to GitHub in the phone's browser.")
    gh_for_git()
    seen, note = [b""], [None]

    def watch(data):
        if seen[0] is not None:
            seen[0] += data
            found = GH_CODE.search(ANSI.sub("", seen[0].decode(errors="replace")))
            if found:
                seen[0] = None
                try:
                    request("clipboard-set", urllib.parse.quote(found.group(1), safe=""))
                    note[0] = found.group(1).encode()
                except Failure:
                    pass
        if note[0] is not None:
            at = data.find(note[0])
            line_end = data.find(b"\n", at + len(note[0]) if at >= 0 else 0)
            if line_end >= 0:
                note[0] = None
                return (data[:line_end + 1] + b"  (The code is copied: paste it on GitHub's page.)\r\n"
                        + data[line_end + 1:])
        return data

    code = run_in_pty(GH_LOGIN, watch)
    if code != 0:
        raise Failure(f"signing in to GitHub didn't work (gh exited with {code})")


def gh_for_git():
    """git signs in to GitHub with gh's login, set before gh auth login so it
    doesn't ask; gh auth setup-git then writes it its own way."""
    key = "credential.https://github.com.helper"
    helpers = subprocess.run(["git", "config", "--global", "--get-all", key], capture_output=True, text=True)
    if "gh auth git-credential" not in helpers.stdout:
        for value in ("", "!gh auth git-credential"):  # "" drops other helpers for GitHub
            subprocess.run(["git", "config", "--global", "--add", key, value], check=True)


def run_in_pty(argv, watch):
    """Runs [argv] on a pseudo-terminal, passing keys in and its output,
    through watch(data), out. Returns its exit code."""
    import fcntl
    import pty
    import select
    import termios
    import tty
    sys.stdout.flush()
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execvp(argv[0], argv)
        finally:
            os._exit(127)
    with contextlib.suppress(OSError):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, fcntl.ioctl(1, termios.TIOCGWINSZ, b"\0" * 8))
    saved = termios.tcgetattr(0) if os.isatty(0) else None
    if saved:
        tty.setraw(0)
    inputs = [fd, 0]
    try:
        while True:
            ready = select.select(inputs, [], [])[0]
            if fd in ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:  # EIO: the program has ended
                    data = b""
                if not data:
                    break
                os.write(1, watch(data))
            if 0 in ready:
                data = os.read(0, 1024)
                if not data:  # stdin ended: pass the end on, as Ctrl+D
                    inputs.remove(0)
                    data = b"\x04"
                os.write(fd, data)
    finally:
        if saved:
            termios.tcsetattr(0, termios.TCSAFLUSH, saved)
        os.close(fd)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def report_body(what, details):
    """The issue as GitHub's form (app-report.yml) would write it, marked
    so a workflow can label it: GitHub drops labels set by non-members."""
    return (f"### What happened\n\n{what}\n\n### App and phone\n\n```text\n{details}\n```\n\n"
            f"{REPORT_MARK}\n")


def ask_what_went_wrong():
    print("What went wrong? (end with an empty line)")
    lines = []
    for line in sys.stdin:
        if not line.strip():
            break
        lines.append(line.rstrip("\n"))
    return "\n".join(lines).strip()


def report_title(what, width=60):
    first = what.splitlines()[0].strip()
    return first if len(first) <= width else first[:width - 1].rstrip() + "…"


def report_details(info):
    try:
        build, name = version_parts(tools_version())
    except Failure:
        build, name = None, None
    lines = [f"{APP_NAME} " + (f"{name} (build {build})" if name else
                               f"build {build}" if build else "version unknown")]
    if info.get("android"):
        maker, model = info.get("maker") or "", info.get("model") or ""
        phone = model if model.lower().startswith(maker.lower()) else f"{maker} {model}".strip()
        lines.append(f"Android {info['android']} (SDK {info.get('sdk')}), {phone}")
    return "\n".join(lines)


def report_link(title, what, details, crash, crash_time):
    """The details with the crash, and the link to a prefilled issue."""
    def link(text):
        query = urllib.parse.urlencode({"template": "app-report.yml", "title": title,
                                        "what": what, "details": text})
        return f"{ISSUES_URL}?{query}"

    full = with_crash(details, crash, crash_time, lambda text: len(link(text)) <= MAX_REPORT_URL)
    return full, link(full)


def with_crash(details, crash, crash_time, fits):
    """The details with the crash; a crash that doesn't fit loses lines from its end."""
    if not crash:
        return details
    when = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(crash_time / 1000)) if crash_time else "time unknown"
    head = f"{details}\n\nLast crash, {when}:\n"
    lines = crash.rstrip("\n").split("\n")
    full = head + "\n".join(lines)
    if fits(full):
        return full
    while lines:
        lines.pop()
        text = head + "\n".join(lines + [CUT_NOTE])
        if fits(text):
            return text
    return details


def cmd_version(args, as_json):
    version = tools_version()
    out(as_json, {"ok": True, "version": version}, version)
    return 0


def cmd_help(args, as_json):
    print(HELP, end="")
    return 0


COMMANDS = {
    "check": cmd_check, "settings": cmd_settings, "get": cmd_get, "set": cmd_set, "reset": cmd_reset,
    "theme": cmd_theme, "keybar": cmd_keybar, "menu": cmd_menu, "edit": cmd_edit,
    "notify": cmd_notify, "hook": cmd_hook, "agent": cmd_agent, "undo": cmd_undo, "open": cmd_open,
    "vibrate": cmd_vibrate, "clipboard": cmd_clipboard, "share": cmd_share,
    "location": cmd_location, "sensor": cmd_sensor, "battery": cmd_battery, "camera": cmd_camera, "torch": cmd_torch,
    "rotation": cmd_rotation, "storage": cmd_storage,
    "audio": cmd_audio, "sound": cmd_sound, "desktop": cmd_desktop, "screen": cmd_screen, "app": cmd_app, "service": cmd_service, "usb": cmd_usb, "bt": cmd_bt, "ble": cmd_ble,
    "fix-links": cmd_fix_links, "uf2": cmd_uf2,
    "install-apk": cmd_install_apk, "android-sdk": cmd_android_sdk, "welcome": cmd_welcome, "notes": cmd_notes, "report": cmd_report, "github": cmd_github, "update": cmd_update, "about": cmd_about, "version": cmd_version, "help": cmd_help,
}


def main(argv):
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    name = args[0] if args else "help"
    if name in ("-h", "--help"):
        name = "help"
    try:
        if name not in COMMANDS:
            raise Failure(f"unknown command '{name}' (mynx help lists them)")
        return COMMANDS[name](args[1:], as_json)
    except Failure as e:
        if as_json:
            print(json.dumps({"ok": False, "error": str(e)}))
        else:
            print(f"mynx: {e}", file=sys.stderr)
        return 2
