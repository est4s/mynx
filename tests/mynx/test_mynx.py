"""Tests for the `mynx` command (tools/bin/mynx).

Run: python3 -m unittest discover -s tests/mynx
"""
import calendar
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

MYNX = os.path.join(os.path.dirname(__file__), "..", "..", "tools", "bin", "mynx")


class FakeApp:
    """Answers requests like the app does (core's MynxRequests)."""

    def __init__(self, folder, replies):
        self.folder = folder
        self.replies = replies  # request name -> reply dict, or a function of the arguments
        self.seen = []  # request names
        self.requests = []  # [name, *args]
        self.stop = threading.Event()
        self.cancelled = False
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while not self.stop.is_set():
            for name in sorted(os.listdir(self.folder)):
                if not name.endswith(".req"):
                    continue
                path = os.path.join(self.folder, name)
                with open(path) as f:
                    lines = f.read().splitlines()
                request = lines[0]
                self.seen.append(request)
                self.requests.append(lines)
                # As the app: a request it doesn't know is refused.
                answer = self.replies.get(request, {"ok": False, "error": f"unknown request '{request}'"})
                if callable(answer):
                    answer = answer(*lines[1:])
                reply = os.path.join(self.folder, name[:-4] + ".reply")
                if "_lines" in answer:
                    answer = self.stream(path[:-4], answer)
                with open(reply + ".tmp", "w") as f:
                    json.dump(answer, f)
                os.rename(reply + ".tmp", reply)
                os.remove(path)
            time.sleep(0.01)


    def stream(self, base, answer):
        """A stream: the readings in "_lines", then the answer, or with
        "_hold" no answer until mynx cancels it."""
        with open(base + ".wait", "w") as f:
            f.write("stream")
        with open(base + ".stream", "a") as f:
            f.writelines(json.dumps(line) + "\n" for line in answer["_lines"])
        if answer.get("_hold"):
            while not os.path.exists(base + ".cancel") and not self.stop.is_set():
                time.sleep(0.01)
            self.cancelled = True
            return answer.get("_stopped", {"ok": True})
        return {k: v for k, v in answer.items() if not k.startswith("_")}


class MynxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.requests = os.path.join(self.tmp.name, "requests")
        os.mkdir(self.requests)
        self.tools = os.path.join(self.tmp.name, "tools")
        os.mkdir(self.tools)
        self.home = os.path.join(self.tmp.name, "home")
        self.config = os.path.join(self.home, ".config", "mynx")
        os.makedirs(self.config)
        self.app = None

    def tearDown(self):
        if self.app:
            self.app.stop.set()
            self.app.thread.join()
        self.tmp.cleanup()

    def start_app(self, replies):
        self.app = FakeApp(self.requests, replies)
        self.app.thread.start()

    def mynx(self, *args, env=None, cwd=None, input=None):
        environ = {"PATH": os.environ["PATH"], "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1"}
        environ.update(env or {})
        return subprocess.run(["python3", MYNX, *args], capture_output=True, text=True, env=environ, cwd=cwd,
                              input=input)

    def wait_for_request(self):
        deadline = time.monotonic() + 5
        while not self.app.requests:
            self.assertLess(time.monotonic(), deadline, "mynx sent no request")
            time.sleep(0.01)

    def popen(self, *args):
        environ = {"PATH": os.environ["PATH"], "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1"}
        return subprocess.Popen(["python3", MYNX, *args], env=environ, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    # --- check -------------------------------------------------------------

    def test_check_with_no_problems(self):
        self.start_app({"check": {"ok": True, "problems": []}})
        run = self.mynx("check")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("No problems", run.stdout)
        self.assertEqual(self.app.seen, ["check"])

    def test_check_lists_problems_by_file_and_fails(self):
        self.start_app({"check": {"ok": True, "problems": [
            {"file": "~/.config/mynx/colors.properties",
             "problems": ["line 1: expected key=value", "line 4: unknown key 'x'"]}]}})
        run = self.mynx("check")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout.splitlines(), [
            "~/.config/mynx/colors.properties",
            "  line 1: expected key=value",
            "  line 4: unknown key 'x'",
        ])

    def test_check_json_passes_the_answer_through(self):
        answer = {"ok": True, "problems": [{"file": "f", "problems": ["p"]}]}
        self.start_app({"check": answer})
        run = self.mynx("check", "--json")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(json.loads(run.stdout), answer)

    def test_cleans_up_its_request_files(self):
        self.start_app({"check": {"ok": True, "problems": []}})
        self.mynx("check")
        self.assertEqual(os.listdir(self.requests), [])

    # --- talking to the app ------------------------------------------------

    def test_outside_the_app_says_so(self):
        run = self.mynx("check", env={"MYNX_REQUESTS": ""})
        self.assertEqual(run.returncode, 2)
        self.assertIn("only works inside the app", run.stderr)

    def test_an_app_that_doesnt_answer_times_out_and_leaves_no_request(self):
        run = self.mynx("check")
        self.assertEqual(run.returncode, 2)
        self.assertIn("didn't answer", run.stderr)
        self.assertEqual(os.listdir(self.requests), [])

    def test_errors_are_json_with_json(self):
        run = self.mynx("check", "--json", env={"MYNX_REQUESTS": ""})
        self.assertEqual(run.returncode, 2)
        reply = json.loads(run.stdout)
        self.assertFalse(reply["ok"])
        self.assertIn("only works inside the app", reply["error"])

    def test_an_error_from_the_app_is_shown(self):
        self.start_app({"check": {"ok": False, "error": "unknown request 'check'"}})
        run = self.mynx("check")
        self.assertEqual(run.returncode, 2)
        self.assertIn("unknown request 'check'", run.stderr)
        self.assertTrue(run.stderr.startswith("mynx: "), run.stderr)

    # --- help and version --------------------------------------------------

    def test_help_lists_the_commands(self):
        for args in [(), ("help",), ("--help",)]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 0)
            self.assertIn("check", run.stdout)
            self.assertIn("--json", run.stdout)

    def test_help_lists_bluetooth(self):
        self.assertIn("\n  bt           bt [list] | bind DEVICE [PORT] | unbind PORT|DEVICE | settings", self.mynx("help").stdout)

    def test_unknown_command_fails_with_help(self):
        run = self.mynx("frobnicate")
        self.assertEqual(run.returncode, 2)
        self.assertIn("unknown command 'frobnicate'", run.stderr)

    def test_version_is_the_installed_tools_version(self):
        with open(os.path.join(self.tools, ".version"), "w") as f:
            f.write("57\n")
        self.assertEqual(self.mynx("version").stdout, "57\n")
        self.assertEqual(json.loads(self.mynx("version", "--json").stdout), {"ok": True, "version": "57"})

    def test_welcome_prints_the_welcome_page(self):
        with open(os.path.join(self.tools, "welcome.txt"), "w") as f:
            f.write("Hello.\n\nMenu  type menu\n")
        run = self.mynx("welcome")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Hello.\n\nMenu  type menu\n")
        self.assertEqual(json.loads(self.mynx("welcome", "--json").stdout),
                         {"ok": True, "text": "Hello.\n\nMenu  type menu\n"})

    def test_welcome_without_its_page_fails(self):
        run = self.mynx("welcome")
        self.assertEqual(run.returncode, 2)
        self.assertIn("welcome.txt", run.stderr)

    # --- notes -------------------------------------------------------------

    RELEASES = [
        {"version": "0.2.0", "published": "2026-11-01T10:00:00Z", "notes": "## What's Changed\n* Two"},
        {"version": "0.1.1", "published": "2026-10-10T17:04:09Z", "notes": "* One and a half"},
        {"version": "0.1.0", "published": "2026-10-10T12:14:05Z", "notes": "* One"},
    ]

    def write_notes(self, version="0.2.0", seen=None, menu_ran=True):
        with open(os.path.join(self.tools, "release-notes.json"), "w") as f:
            json.dump(self.RELEASES, f)
        with open(os.path.join(self.tools, ".version"), "w") as f:
            f.write(f"90-1760000000-{version}\n")
        state = os.path.join(self.home, ".local", "state", "mynx")
        os.makedirs(state)
        if seen:
            with open(os.path.join(state, "notes-seen"), "w") as f:
                f.write(seen + "\n")
        if menu_ran:
            with open(os.path.join(state, "menu"), "w") as f:
                f.write("welcomed=1\n")
        return os.path.join(state, "notes-seen")

    def test_notes_shows_every_release_newest_first(self):
        self.write_notes()
        run = self.mynx("notes")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "mynx 0.2.0 · 2026-11-01\n\nWhat's Changed\n• Two\n\n"
                                     "mynx 0.1.1 · 2026-10-10\n\n• One and a half\n\n"
                                     "mynx 0.1.0 · 2026-10-10\n\n• One\n")
        self.assertEqual(json.loads(self.mynx("notes", "--json").stdout),
                         {"ok": True, "releases": self.RELEASES})

    def test_notes_without_the_notes_file_fails(self):
        run = self.mynx("notes")
        self.assertEqual(run.returncode, 2)
        self.assertIn("release-notes.json", run.stderr)

    def test_notes_new_shows_the_releases_since_the_one_seen(self):
        self.write_notes(seen="0.1.0")
        run = self.mynx("notes", "new")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(run.stdout.startswith("What's new in mynx\n\nmynx 0.2.0"), run.stdout)
        self.assertIn("mynx 0.1.1", run.stdout)
        self.assertNotIn("mynx 0.1.0", run.stdout)
        answer = json.loads(self.mynx("notes", "new", "--json").stdout)
        self.assertEqual(answer, {"ok": True, "current": "0.2.0", "seen": "0.1.0",
                                  "releases": self.RELEASES[:2]})

    def test_notes_new_prints_nothing_once_seen(self):
        self.write_notes(seen="0.2.0")
        run = self.mynx("notes", "new")
        self.assertEqual((run.returncode, run.stdout), (0, ""), run.stderr)

    def test_notes_new_after_updating_from_before_notes_shows_this_version(self):
        self.write_notes()
        run = self.mynx("notes", "new")
        self.assertIn("mynx 0.2.0", run.stdout)
        self.assertNotIn("mynx 0.1.1", run.stdout)

    def test_notes_new_on_a_new_install_shows_nothing(self):
        # The menu hasn't run yet: the welcome page comes instead.
        self.write_notes(menu_ran=False)
        self.assertEqual(self.mynx("notes", "new").stdout, "")

    def test_notes_new_changes_nothing_and_seen_records_this_version(self):
        seen = self.write_notes(seen="0.1.0")
        self.mynx("notes", "new")
        with open(seen) as f:
            self.assertEqual(f.read(), "0.1.0\n")
        run = self.mynx("notes", "seen")
        self.assertEqual(run.returncode, 0, run.stderr)
        with open(seen) as f:
            self.assertEqual(f.read(), "0.2.0\n")
        self.assertEqual(self.mynx("notes", "new").stdout, "")
        self.assertEqual(json.loads(self.mynx("notes", "seen", "--json").stdout), {"ok": True, "seen": "0.2.0"})

    def test_notes_with_something_else_is_a_usage_error(self):
        run = self.mynx("notes", "old")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx notes", run.stderr)

    # --- about -------------------------------------------------------------

    LICENSES = ["MIT", "GPL-2.0", "LGPL-3.0", "GPL-3.0", "Apache-2.0", "OFL-1.1", "OFL-1.1-pixelify-sans",
                "MIT-usb-serial-for-android", "X11-libraries"]

    def write_about_files(self):
        with open(os.path.join(self.tools, ".version"), "w") as f:
            f.write("57-1700000000000\n")
        os.mkdir(os.path.join(self.tools, "licenses"))
        for name in self.LICENSES:
            with open(os.path.join(self.tools, "licenses", name + ".txt"), "w") as f:
                f.write(f"full text of {name}\n")

    def test_about_shows_the_version_credits_and_license_texts(self):
        self.write_about_files()
        run = self.mynx("about")
        self.assertEqual(run.returncode, 0, run.stderr)
        text = run.stdout
        self.assertIn("mynx", text)
        self.assertIn("build 57", text)
        for part in ["proot", "https://github.com/termux/proot", "GPL-2.0",
                     "talloc", "LGPL-3.0", "https://www.samba.org/ftp/talloc/",
                     "terminal-view", "v0.118.3", "https://github.com/termux/termux-app", "Apache-2.0",
                     "JetBrains Mono Nerd Font", "OFL-1.1",
                     "Pixelify Sans", "https://github.com/google/fonts",
                     "usb-serial-for-android", "https://github.com/mik3y/usb-serial-for-android",
                     "Debian", "/usr/share/doc/", "PulseAudio",
                     "separate program", "https://github.com/est4s/mynx/tree/main/proot",
                     "Termux:X11", "https://github.com/termux/termux-x11", "GPL-3.0",
                     "X.Org X server", "21.1.26", "https://gitlab.freedesktop.org/xorg/xserver",
                     "https://github.com/est4s/mynx/tree/main/x11", "x11-source.tar.xz"]:
            self.assertIn(part, text)
        for name in self.LICENSES:
            self.assertIn(f"full text of {name}", text)

    def test_about_states_the_apps_own_license_and_source(self):
        self.write_about_files()
        text = self.mynx("about").stdout
        credits = text[:text.index("Made with:")]
        self.assertIn("MIT License", credits)
        self.assertNotIn("General Public License", credits)
        self.assertIn("https://github.com/est4s/mynx", credits)
        answer = json.loads(self.mynx("about", "--json").stdout)
        self.assertEqual(answer["license"], "MIT")
        self.assertEqual(answer["source"], "https://github.com/est4s/mynx")

    def test_about_fits_the_phone_screen(self):
        self.write_about_files()
        lines = self.mynx("about").stdout.splitlines()
        credits = lines[:lines.index(next(l for l in lines if "full text of" in l))]
        for line in credits:
            self.assertLessEqual(len(line), 56, line)

    def test_about_json_lists_the_components(self):
        self.write_about_files()
        answer = json.loads(self.mynx("about", "--json").stdout)
        self.assertTrue(answer["ok"])
        self.assertEqual(answer["name"], "mynx")
        self.assertEqual(answer["version"], "57-1700000000000")
        self.assertEqual(answer["build"], "57")
        by_name = {c["name"]: c for c in answer["components"]}
        self.assertEqual(by_name["proot"]["license"], "GPL-2.0-or-later")
        self.assertEqual(by_name["proot"]["source"], "https://github.com/termux/proot")
        self.assertEqual(by_name["talloc"]["license"], "LGPL-3.0-or-later")
        self.assertEqual(by_name["Termux:X11"]["license"], "GPL-3.0")
        self.assertEqual(by_name["Termux:X11"]["source"], "https://github.com/termux/termux-x11")
        self.assertEqual(by_name["X.Org X server and libraries"]["license"], "X11-libraries")
        for c in answer["components"]:
            self.assertEqual(set(c), {"name", "version", "license", "source", "note"}, c)
            self.assertTrue(c["license"] and c["source"], c)

    def test_about_shows_the_version_name_when_the_app_wrote_one(self):
        self.write_about_files()
        with open(os.path.join(self.tools, ".version"), "w") as f:
            f.write("57-1700000000000-0.1.0\n")
        self.assertIn("version 0.1.0 (build 57)", self.mynx("about").stdout)
        answer = json.loads(self.mynx("about", "--json").stdout)
        self.assertEqual(answer["version_name"], "0.1.0")
        self.assertEqual(answer["build"], "57")

    def test_about_json_has_no_version_name_from_older_apps(self):
        self.write_about_files()
        self.assertIsNone(json.loads(self.mynx("about", "--json").stdout)["version_name"])

    def test_about_without_a_version_file_still_shows_the_credits(self):
        os.mkdir(os.path.join(self.tools, "licenses"))
        run = self.mynx("about")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("proot", run.stdout)
        self.assertIsNone(json.loads(self.mynx("about", "--json").stdout)["version"])

    def test_about_has_every_license_text_it_names(self):
        sys.path.insert(0, os.path.join(os.path.dirname(MYNX), "..", "lib"))
        from mynx import cli
        shipped = os.path.join(os.path.dirname(MYNX), "..", "licenses")
        for name in cli.LICENSE_FILES:
            self.assertTrue(os.path.getsize(os.path.join(shipped, name + ".txt")) > 1000, name)
        for c in cli.COMPONENTS:
            for license in c["license"].replace("-or-later", "").split():
                if license[0].isupper():
                    self.assertIn(license, cli.LICENSE_FILES, c["name"])

    def test_about_on_a_terminal_goes_through_the_pager(self):
        import pty
        self.write_about_files()
        paged = os.path.join(self.tmp.name, "paged")
        pager = os.path.join(self.tmp.name, "less")
        with open(pager, "w") as f:
            f.write(f"#!/bin/sh\ncat >{paged}\n")
        os.chmod(pager, 0o755)
        main, side = pty.openpty()
        environ = {"PATH": self.tmp.name + os.pathsep + os.environ["PATH"], "HOME": self.home,
                   "MYNX_TOOLS": self.tools}
        proc = subprocess.run(["python3", MYNX, "about"], stdout=side, stderr=side, env=environ, timeout=20)
        os.close(side)
        os.close(main)
        self.assertEqual(proc.returncode, 0)
        with open(paged) as f:
            text = f.read()
        self.assertIn("https://github.com/termux/proot", text)
        self.assertIn("full text of GPL-2.0", text)

    def test_paging_shows_the_pager_key_bar(self):
        # The menu's bar would stay up, and its Back (h) is less's help.
        import pty
        self.write_about_files()
        log = os.path.join(self.tmp.name, "keybar.log")
        for name, body in (("less", "cat >/dev/null"), ("keybar", f'echo "$@" >{log}; shift; exec "$@"')):
            path = os.path.join(self.tmp.name, name)
            with open(path, "w") as f:
                f.write(f"#!/bin/sh\n{body}\n")
            os.chmod(path, 0o755)
        main, side = pty.openpty()
        environ = {"PATH": self.tmp.name + os.pathsep + os.environ["PATH"], "HOME": self.home,
                   "MYNX_TOOLS": self.tools}
        proc = subprocess.run(["python3", MYNX, "about"], stdout=side, stderr=side, env=environ, timeout=20)
        os.close(side)
        os.close(main)
        self.assertEqual(proc.returncode, 0)
        with open(log) as f:
            self.assertEqual(f.read(), "pager,shell less\n")


    # --- settings ----------------------------------------------------------

    SETTINGS = {"ok": True, "problems": [], "settings": [
        {"key": "font-size", "value": "14", "default": "12", "description": "Text size.", "choices": None},
        {"key": "cursor-style", "value": "block", "default": "block", "description": "Cursor shape.",
         "choices": ["block", "underline", "bar"]},
    ]}

    def test_settings_lists_values_with_descriptions(self):
        self.start_app({"settings": self.SETTINGS})
        run = self.mynx("settings")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), [
            "font-size = 14  (default 12)",
            "  Text size.",
            "cursor-style = block  (block, underline, bar)",
            "  Cursor shape.",
        ])

    def test_settings_json(self):
        self.start_app({"settings": self.SETTINGS})
        self.assertEqual(json.loads(self.mynx("settings", "--json").stdout), self.SETTINGS)

    def test_get_prints_one_value(self):
        self.start_app({"settings": self.SETTINGS})
        self.assertEqual(self.mynx("get", "font-size").stdout, "14\n")
        run = self.mynx("get", "colour")
        self.assertEqual(run.returncode, 2)
        self.assertIn("unknown setting 'colour'", run.stderr)

    def test_set_sends_the_key_and_value(self):
        self.start_app({"set": lambda k, v: {"ok": True, "key": k, "value": v}})
        run = self.mynx("set", "font-size", "16")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "font-size = 16\n")
        self.assertEqual(self.app.requests, [["set", "font-size", "16"]])

    def test_set_joins_a_value_with_spaces(self):
        self.start_app({"set": lambda k, v: {"ok": True, "key": k, "value": v}})
        self.mynx("set", "font", "/root/My", "Font.ttf")
        self.assertEqual(self.app.requests, [["set", "font", "/root/My Font.ttf"]])

    def test_commands_say_what_arguments_they_need(self):
        run = self.mynx("set", "font-size")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx set KEY VALUE", run.stderr)

    def test_reset_one_setting_or_all(self):
        self.start_app({"reset": lambda k: {"ok": True, "key": k, "value": "12"} if k != "all" else {"ok": True, "key": "all"}})
        self.assertEqual(self.mynx("reset", "font-size").stdout, "font-size = 12 (default)\n")
        self.assertEqual(self.mynx("reset", "all").stdout, "All settings back to their defaults\n")
        self.assertEqual(self.app.requests, [["reset", "font-size"], ["reset", "all"]])
        self.assertIn("usage: mynx reset KEY|all", self.mynx("reset").stderr)

    # --- themes ------------------------------------------------------------

    THEMES = {"ok": True, "current": "nord", "themes": [
        {"name": "neon", "source": "built-in"}, {"name": "nord", "source": "built-in"},
        {"name": "mine", "source": "~/.config/mynx/themes/mine.colors.properties"}]}

    def test_theme_list_marks_the_current_one(self):
        self.start_app({"themes": self.THEMES})
        for args in [("theme",), ("theme", "list")]:
            self.assertEqual(self.mynx(*args).stdout.splitlines(), [
                "  neon", "* nord", "  mine  (~/.config/mynx/themes/mine.colors.properties)"])

    def test_theme_set_and_show(self):
        self.start_app({"theme-set": lambda n: {"ok": True, "name": n},
                        "theme-show": lambda n: {"ok": True, "name": n, "source": "built-in", "text": "background=#000000\n"}})
        self.assertEqual(self.mynx("theme", "set", "nord").stdout, "Theme: nord\n")
        self.assertEqual(self.mynx("theme", "show", "nord").stdout, "background=#000000\n")
        self.assertEqual(self.app.requests, [["theme-set", "nord"], ["theme-show", "nord"]])

    def test_theme_reset(self):
        self.start_app({"theme-reset": {"ok": True, "name": "neon"}})
        self.assertEqual(self.mynx("theme", "reset").stdout, "Theme: neon (the default)\n")

    def test_theme_unknown_subcommand(self):
        run = self.mynx("theme", "paint")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx theme", run.stderr)

    # --- key bars ----------------------------------------------------------

    def test_keybar_list(self):
        self.start_app({"keybars": {"ok": True, "keybars": [
            {"name": "htop", "builtIn": False, "file": "~/.config/mynx/keybars/htop.conf"},
            {"name": "nnn", "builtIn": True, "file": "~/.config/mynx/keybars/nnn.conf"},
            {"name": "shell", "builtIn": True, "file": None}]}})
        self.assertEqual(self.mynx("keybar", "list").stdout.splitlines(), [
            "htop   yours    ~/.config/mynx/keybars/htop.conf",
            "nnn    edited   ~/.config/mynx/keybars/nnn.conf",
            "shell  built-in",
        ])

    def test_keybar_show_edit_reset(self):
        self.start_app({
            "keybar-show": lambda n: {"ok": True, "name": n, "file": None, "text": "Quit = q\n"},
            "keybar-edit": lambda n: {"ok": True, "file": f"~/.config/mynx/keybars/{n}.conf"},
            "keybar-reset": lambda n: {"ok": True}})
        self.assertEqual(self.mynx("keybar", "show", "nnn").stdout, "Quit = q\n")
        self.assertEqual(self.mynx("keybar", "edit", "nnn").stdout.splitlines()[0],
                         "Edit ~/.config/mynx/keybars/nnn.conf, then run mynx check.")
        self.assertEqual(self.mynx("keybar", "reset", "nnn").stdout, "nnn: back to the built-in bar\n")
        self.assertEqual([r[0] for r in self.app.requests], ["keybar-show", "keybar-edit", "keybar-reset"])


    # --- menu --------------------------------------------------------------

    def write(self, path, text, mode=0o644):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def test_menu_show_prints_the_menu_in_use(self):
        self.write(os.path.join(self.tools, "menu.conf"), "Terminal = shell\n")
        self.assertEqual(self.mynx("menu").stdout, "Terminal = shell\n")
        self.write(os.path.join(self.config, "menu.conf"), "Mine = files\n")
        self.assertEqual(self.mynx("menu", "show").stdout, "Mine = files\n")
        self.assertEqual(json.loads(self.mynx("menu", "show", "--json").stdout),
                         {"ok": True, "file": "~/.config/mynx/menu.conf", "text": "Mine = files\n"})

    def test_menu_edit_copies_the_built_in_menu_once(self):
        self.write(os.path.join(self.tools, "menu.conf"), "Terminal = shell\n")
        run = self.mynx("menu", "edit")
        self.assertEqual(run.stdout.splitlines()[0], "Edit ~/.config/mynx/menu.conf, then run mynx check.")
        mine = os.path.join(self.config, "menu.conf")
        with open(mine) as f:
            self.assertEqual(f.read(), "Terminal = shell\n")
        self.write(mine, "Mine = files\n")
        self.mynx("menu", "edit")
        with open(mine) as f:
            self.assertEqual(f.read(), "Mine = files\n")

    def test_menu_reset_removes_the_users_menu(self):
        mine = os.path.join(self.config, "menu.conf")
        self.write(mine, "Mine = files\n")
        self.assertEqual(self.mynx("menu", "reset").stdout, "Menu: back to the built-in one\n")
        self.assertFalse(os.path.exists(mine))
        run = self.mynx("menu", "reset")
        self.assertEqual(run.returncode, 2)
        self.assertIn("already the built-in menu", run.stderr)

    def test_check_includes_problems_in_the_users_menu(self):
        # The menu checks its own file: menu --check FILE.
        self.write(os.path.join(self.tools, "bin", "menu"),
                   '#!/bin/sh\n[ "$1" = --check ] && echo "line 2: bad $2" && exit 1\n', 0o755)
        self.write(os.path.join(self.config, "menu.conf"), "x\n")
        self.start_app({"check": {"ok": True, "problems": []}})
        run = self.mynx("check")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout.splitlines(), [
            "~/.config/mynx/menu.conf",
            f"  line 2: bad {self.config}/menu.conf",
        ])

    # --- notify ------------------------------------------------------------

    def notify_app(self, shown=True):
        reply = {"ok": True, "shown": True} if shown else {"ok": True, "shown": False, "reason": "agent-notify is off"}
        self.start_app({"notify": lambda *args: reply})

    def test_notify_sends_title_text_and_tab(self):
        self.notify_app()
        run = self.mynx("notify", "Build done", "all", "tests", "pass", env={"MYNX_SHELL": "4"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Notification shown\n")
        self.assertEqual(self.app.requests, [["notify", "Build done", "all tests pass", "shell=4"]])

    def test_notify_if_away_and_without_text(self):
        self.notify_app()
        self.mynx("notify", "--if-away", "Hi")
        self.assertEqual(self.app.requests, [["notify", "Hi", "", "if-away"]])

    def test_notify_turns_line_breaks_into_spaces(self):
        self.notify_app()
        self.mynx("notify", "two\nlines", "and\nmore")
        self.assertEqual(self.app.requests, [["notify", "two lines", "and more"]])

    def test_notify_says_why_nothing_was_shown(self):
        self.notify_app(shown=False)
        run = self.mynx("notify", "Hi")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, "Not shown: agent-notify is off\n")

    def test_notify_needs_a_title(self):
        run = self.mynx("notify")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx notify", run.stderr)

    # --- hook (agents' notification hooks) -----------------------------------

    def hook(self, event, env=None, **fields):
        return self.hook_as("claude", event, env, **fields)

    def hook_as(self, agent, event, env=None, **fields):
        data = {"hook_event_name": event, "session_id": "s1", "cwd": "/root/project", **fields}
        environ = {"TMPDIR": self.tmp.name, "MYNX_SHELL": "2", **(env or {})}
        run = subprocess.run(["python3", MYNX, "hook", agent], input=json.dumps(data),
                             capture_output=True, text=True,
                             env={"PATH": os.environ["PATH"], "MYNX_REQUESTS": self.requests,
                                  "HOME": self.home, "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1",
                                  **environ})
        return run

    def turn_started(self, seconds_ago, agent="claude"):
        folder = os.path.join(self.tmp.name, "mynx-agent-turns")
        os.makedirs(folder, exist_ok=True)
        self.write(os.path.join(folder, f"{agent}-s1"), f"{time.time() - seconds_ago}\n")

    def test_hook_records_when_a_turn_starts_without_asking_the_app(self):
        self.notify_app()
        run = self.hook("UserPromptSubmit", prompt="hi")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "mynx-agent-turns", "claude-s1")))
        self.assertEqual(self.app.requests, [])

    def test_hook_at_the_end_of_a_turn_sends_how_long_it_took(self):
        self.notify_app()
        self.turn_started(seconds_ago=42)
        run = self.hook("Stop")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "")
        (request,) = self.app.requests
        self.assertEqual(request[:-1], ["notify", "Claude Code", "Your turn (project)", "shell=2", "if-away", "agent"])
        self.assertIn(request[-1], ["took=42", "took=43", "took=44"])  # a slow phone takes a moment
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "mynx-agent-turns", "claude-s1")))

    def test_hook_end_of_a_turn_it_didnt_see_start_is_ignored(self):
        self.notify_app()
        self.assertEqual(self.hook("Stop").returncode, 0)
        self.assertEqual(self.app.requests, [])

    def test_hook_passes_on_what_the_agent_needs(self):
        self.notify_app()
        self.hook("Notification", message="Claude needs your permission to use Bash")
        self.assertEqual(self.app.requests, [["notify", "Claude Code", "Claude needs your permission to use Bash",
                                              "shell=2", "if-away", "agent"]])

    def test_hook_says_nothing_for_a_chat(self):
        self.notify_app()
        self.hook("Notification", env={"MYNX_CHAT": "1"}, message="Claude needs your permission to use Bash")
        self.assertEqual(self.app.requests, [])

    def test_hook_never_fails_the_agent(self):
        # No app answering, and garbage input: still exit 0 and say nothing,
        # since an agent may treat a failing hook as a reason to stop or retry.
        self.turn_started(seconds_ago=99)
        self.assertEqual(self.hook("Stop").returncode, 0)
        run = subprocess.run(["python3", MYNX, "hook", "claude"], input="not json",
                             capture_output=True, text=True,
                             env={"PATH": os.environ["PATH"], "TMPDIR": self.tmp.name})
        self.assertEqual((run.returncode, run.stdout), (0, ""))

    def test_hook_for_an_unknown_agent(self):
        run = self.mynx("hook", "skynet")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx hook claude|codex|gemini", run.stderr)

    # --- agent -------------------------------------------------------------

    def fake_commands(self, **scripts):
        """Puts fake commands first on the PATH; returns that PATH."""
        bin_dir = os.path.join(self.tmp.name, "bin")
        for name, body in scripts.items():
            self.write(os.path.join(bin_dir, name), "#!/bin/sh\n" + body + "\n", 0o755)
        # Not the real PATH: the machine running the tests may have the real agents.
        return bin_dir + ":/usr/bin:/bin"

    def agent(self, *args, stdin="", path=None):
        environ = {"PATH": path or "/usr/bin:/bin", "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1"}
        return subprocess.run(["python3", MYNX, "agent", *args], input=stdin, capture_output=True,
                              text=True, env=environ)

    def claude_settings(self):
        with open(os.path.join(self.home, ".claude", "settings.json")) as f:
            return json.load(f)

    def test_agent_list_says_what_is_installed_and_notifying(self):
        path = self.fake_commands(claude="true")
        self.agent("notify", "claude", "on")
        run = self.agent("list", path=path)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), [
            "claude  Claude Code  installed      notifications on",
            "codex   Codex        not installed  notifications off",
            "gemini  Gemini CLI   not installed  notifications off",
        ])
        answer = json.loads(self.agent("list", "--json", path=path).stdout)
        self.assertEqual(answer["agents"][0],
                         {"name": "claude", "title": "Claude Code", "installed": True, "notify": True,
                          "config": "~/.claude/settings.json"})

    def test_agent_notify_on_and_off_edits_the_agents_config(self):
        self.write(os.path.join(self.home, ".claude", "settings.json"), '{"model": "opus"}\n')
        run = self.agent("notify", "claude", "on")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Claude Code notifications: on (hooks in ~/.claude/settings.json)\n")
        self.assertEqual(sorted(self.claude_settings()["hooks"]), ["Notification", "Stop", "UserPromptSubmit"])
        self.assertEqual(self.agent("notify", "claude", "off").stdout, "Claude Code notifications: off\n")
        self.assertEqual(self.claude_settings(), {"model": "opus"})

    def test_agent_notify_leaves_a_broken_config_alone(self):
        self.write(os.path.join(self.home, ".claude", "settings.json"), "{oops")
        run = self.agent("notify", "claude", "on")
        self.assertEqual(run.returncode, 2)
        self.assertIn("~/.claude/settings.json", run.stderr)
        with open(os.path.join(self.home, ".claude", "settings.json")) as f:
            self.assertEqual(f.read(), "{oops")

    def test_agent_install_shows_the_commands_and_asks_first(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", "claude", stdin="n\n", path=path)
        self.assertIn("curl -fsSL https://claude.ai/install.sh | bash", run.stdout)
        self.assertNotIn("RAN-INSTALLER", run.stdout)
        self.assertEqual(run.returncode, 1)

    def test_agent_install_runs_the_installer_then_asks_about_notifications(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", "claude", stdin="y\ny\n", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("RAN-INSTALLER", run.stdout)
        self.assertIn("notifications", run.stdout)
        self.assertIn("Stop", self.claude_settings()["hooks"])

    def test_agent_install_shows_the_silent_download_growing(self):
        installer = ('d=$HOME/.claude/downloads; mkdir -p $d; '
                     'head -c 2000000 /dev/zero > $d/claude; sleep 1; '
                     'head -c 5000000 /dev/zero > $d/claude; sleep 1; echo Setting up')
        path = self.fake_commands(curl=f"echo '{installer}'")
        run = self.agent("install", "claude", "--yes", "--no-notify", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Downloading Claude Code: 5 MB", run.stdout)
        self.assertIn("\x1b[KSetting up", run.stdout)  # text mode reads "\r" as "\n"

    def test_agent_install_without_questions(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", "claude", "--yes", "--no-notify", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("RAN-INSTALLER", run.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "settings.json")))
        self.agent("install", "claude", "--yes", "--notify", path=path)
        self.assertIn("Stop", self.claude_settings()["hooks"])

    def test_agent_install_stops_when_a_step_fails(self):
        path = self.fake_commands(curl="exit 7")
        run = self.agent("install", "claude", "--yes", "--notify", path=path)
        self.assertEqual(run.returncode, 2)
        self.assertIn("failed", run.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "settings.json")))

    def test_agent_install_without_a_name_lets_you_pick(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", stdin="1\ny\nn\n\n", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("1) Claude Code", run.stdout)
        self.assertIn("RAN-INSTALLER", run.stdout)

    def codex_config(self):
        try:
            with open(os.path.join(self.home, ".codex", "config.toml")) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def test_codex_install_asks_to_turn_its_sandbox_off(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", "codex", stdin="y\ny\nn\n", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Codex can only run commands here with its sandbox\nturned off.", run.stdout)
        self.assertLess(run.stdout.index("Turn Codex's sandbox off? [y/N]"), run.stdout.index("RAN-INSTALLER"))
        self.assertEqual(self.codex_config(), 'sandbox_mode = "danger-full-access"\n')
        self.assertIn("Sandbox: off", run.stdout)

    def test_codex_installer_runs_without_its_own_questions(self):
        # Its own "Start Codex now?" ran Codex inside the install step,
        # and quitting Codex failed the step before the sandbox was off.
        path = self.fake_commands(curl='echo "echo NON_INTERACTIVE=\\$CODEX_NON_INTERACTIVE"')
        run = self.agent("install", "codex", "--yes", "--no-notify", "--sandbox-off", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("NON_INTERACTIVE=1", run.stdout)

    def test_codex_install_with_its_sandbox_on_when_asked_twice(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", "codex", stdin="n\ny\ny\nn\n", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Install Codex anyway, with its sandbox on?", run.stdout)
        self.assertIn("RAN-INSTALLER", run.stdout)
        self.assertIsNone(self.codex_config())
        self.assertIn("Sandbox: on", run.stdout)

    def test_codex_not_installed_when_both_answers_are_no(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", "codex", stdin="n\nn\n", path=path)
        self.assertEqual(run.returncode, 1)
        self.assertNotIn("RAN-INSTALLER", run.stdout)
        self.assertIn("Not installed.", run.stdout)

    def test_codex_install_without_questions(self):
        path = self.fake_commands(curl='echo "echo RAN-INSTALLER"')
        run = self.agent("install", "codex", "--yes", "--no-notify", "--sandbox-off", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.codex_config(), 'sandbox_mode = "danger-full-access"\n')
        os.remove(os.path.join(self.home, ".codex", "config.toml"))
        run = self.agent("install", "codex", "--yes", "--no-notify", "--sandbox-on", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIsNone(self.codex_config())
        self.assertEqual(self.agent("install", "codex", "--sandbox-on", "--sandbox-off").returncode, 2)

    def test_agent_list_for_scripts(self):
        path = self.fake_commands(claude="true")
        self.assertEqual(self.agent("list", "--tsv", path=path).stdout,
                         "claude\tClaude Code\tinstalled\ncodex\tCodex\t\ngemini\tGemini CLI\t\n")

    def test_agent_start_runs_an_installed_agent(self):
        path = self.fake_commands(gemini='echo "GEMINI STARTED $*"')
        run = self.agent("start", "gemini", path=path)
        self.assertEqual((run.returncode, run.stdout), (0, "GEMINI STARTED \n"))

    def test_agent_start_gives_claude_a_socket_and_fullscreen(self):
        sockets = os.path.join(self.home, ".cache", "mynx", "claude-msg")
        os.makedirs(sockets)
        self.write(os.path.join(sockets, "999999999-1.sock"), "")  # a session that's gone
        path = self.fake_commands(claude='echo "$CLAUDE_CODE_NO_FLICKER $*"')
        run = self.agent("start", "claude", "--resume", "a b", path=path)
        self.assertEqual(run.returncode, 0, run.stderr)
        flicker, flag, socket, *rest = run.stdout.split(" ", 3)
        self.assertEqual((flicker, flag, rest), ("1", "--messaging-socket-path", ["--resume a b\n"]))
        self.assertEqual(os.path.dirname(socket), sockets)
        self.assertRegex(os.path.basename(socket), r"^\d+-\d+\.sock$")
        self.assertEqual(os.stat(sockets).st_mode & 0o777, 0o700)
        self.assertFalse(os.path.exists(os.path.join(sockets, "999999999-1.sock")))

    def test_agent_start_shows_the_agents_key_bar_then_puts_the_old_one_back(self):
        bar_file = os.path.join(self.tmp.name, "keybar")
        self.write(bar_file, "menu")
        path = self.fake_commands(codex=f'echo "BAR $(cat {bar_file}) $*"; exit 3')
        environ = {"PATH": path, "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1", "MYNX_KEYBAR_FILE": bar_file}
        run = subprocess.run(["python3", MYNX, "agent", "start", "codex", "--search"], capture_output=True,
                             text=True, env=environ)
        self.assertEqual((run.returncode, run.stdout), (3, "BAR codex,agent --search\n"))
        with open(bar_file) as f:
            self.assertEqual(f.read(), "menu")

    def test_agent_start_offers_to_install_a_missing_agent_then_starts_it(self):
        local_bin = os.path.join(self.home, ".local", "bin")
        installer = (f'mkdir -p {local_bin}; printf "#!/bin/sh\\necho CLAUDE STARTED\\n" >{local_bin}/claude; '
                     f'chmod +x {local_bin}/claude')
        path = self.fake_commands(curl=f"echo '{installer}'")
        run = self.agent("start", "claude", stdin="y\nn\n\n", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Claude Code isn't installed yet.", run.stdout)
        self.assertIn("Start Claude Code now? [Y/n]", run.stdout)
        self.assertTrue(run.stdout.endswith("CLAUDE STARTED\n"), run.stdout)

    def without_ps(self, path):
        """[path] with bash and python3, but no ps."""
        tools = os.path.join(self.tmp.name, "no-ps")
        os.makedirs(tools, exist_ok=True)
        for name in ("bash", "python3", "sh"):
            os.symlink(shutil.which(name), os.path.join(tools, name))
        return path.split(":")[0] + ":" + tools

    def test_agent_start_offers_what_an_installed_agent_still_needs(self):
        path = self.without_ps(self.fake_commands(codex='echo "CODEX STARTED"',
                                                  **{"apt-get": 'echo "APT $*"'}))
        run = self.agent("start", "codex", stdin="y\n", path=path)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Codex needs ps, which isn't installed", run.stdout)
        self.assertIn("APT install -y procps", run.stdout)
        self.assertTrue(run.stdout.endswith("CODEX STARTED\n"), run.stdout)

    def test_agent_start_when_you_decline_the_install(self):
        path = self.fake_commands(curl="echo true")
        run = self.agent("start", "claude", stdin="n\n", path=path)
        self.assertEqual(run.returncode, 1)
        self.assertIn("Not installed.", run.stdout)

    def test_agent_start_without_a_name_lets_you_pick(self):
        path = self.fake_commands(codex='echo "CODEX STARTED"')
        run = self.agent("start", stdin="2\n", path=path)
        self.assertIn("2) Codex", run.stdout)
        self.assertTrue(run.stdout.endswith("CODEX STARTED\n"), run.stdout)

    def test_agent_usage(self):
        for args in [("frob",), ("install", "skynet"), ("notify", "claude"), ("notify", "claude", "loud"),
                     ("start", "skynet")]:
            run = self.agent(*args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("mynx agent", run.stderr)

    def test_hook_for_codex_and_gemini(self):
        self.notify_app()
        self.hook_as("codex", "PermissionRequest", tool_name="Bash")
        self.hook_as("gemini", "Notification", message="Allow write_file?")
        self.turn_started(seconds_ago=50, agent="gemini")
        run = self.hook_as("gemini", "AfterAgent")
        self.assertEqual(run.stdout, "{}\n")  # Gemini CLI wants JSON on stdout
        self.assertEqual([r[1:3] for r in self.app.requests], [
            ["Codex", "Wants to run Bash"], ["Gemini CLI", "Allow write_file?"], ["Gemini CLI", "Your turn (project)"]])

    # --- undo --------------------------------------------------------------

    def test_undo_says_what_it_took_back(self):
        self.start_app({"undo": {"ok": True, "undone": "set font-size 16"}})
        run = self.mynx("undo")
        self.assertEqual((run.returncode, run.stdout), (0, "Undid: set font-size 16\n"))
        self.assertEqual(self.app.requests, [["undo"]])

    def test_undo_with_nothing_to_undo(self):
        self.start_app({"undo": {"ok": True, "undone": None}})
        run = self.mynx("undo")
        self.assertEqual((run.returncode, run.stdout), (1, "Nothing to undo\n"))

    def test_undo_list(self):
        # mynx shows local times; pin its zone so the test passes in any zone.
        noon = calendar.timegm((2026, 10, 4, 12, 5, 0)) * 1000
        self.start_app({"undo-list": {"ok": True, "keep": 3, "steps": [
            {"reason": "theme set nord", "time": noon}, {"reason": "edits by hand", "time": noon}]}})
        run = self.mynx("undo", "--list", env={"TZ": "UTC"})
        self.assertEqual(run.stdout.splitlines(), [
            "1. theme set nord  (12:05)", "2. edits by hand  (12:05)", "mynx undo takes back 1. (keeps 3: undo-keep)"])

    def test_undo_list_when_empty(self):
        self.start_app({"undo-list": {"ok": True, "keep": 1, "steps": []}})
        self.assertEqual(self.mynx("undo", "--list").stdout, "Nothing to undo (keeps 1: undo-keep)\n")

    def test_menu_edit_and_reset_are_recorded_for_undo(self):
        self.start_app({"check": {"ok": True, "problems": []}})
        self.write(os.path.join(self.tools, "menu.conf"), "Terminal = shell\n")
        self.mynx("menu", "edit")
        self.mynx("menu", "reset")
        self.assertEqual(self.app.requests, [["check", "menu edit"], ["check", "menu reset"]])

    # --- report ------------------------------------------------------------

    PIXEL = {"ok": True, "android": "16", "sdk": 36, "maker": "Google", "model": "Pixel 10",
             "crash": "java.lang.IllegalStateException: boom\n\tat X.y(X.kt:1)",
             "crash_time": 1760000000000}

    # A gh that isn't signed in, so the real one (the machine running the
    # tests may have it) never files an issue.
    GH_SIGNED_OUT = 'echo "You are not logged into any GitHub hosts." >&2; exit 1'

    def fake_gh(self, login="est4s", create="ok"):
        """A signed-in gh that records `issue create` (its args and body)."""
        log = os.path.join(self.tmp.name, "gh")
        return f'''
case "$1 $2" in
  "api user") echo {login} ;;
  "issue create")
    printf '%s\\n' "$@" > {log}.args; cat > {log}.body
    {'echo https://github.com/est4s/mynx/issues/7' if create == "ok" else 'echo "HTTP 502: Bad Gateway" >&2; exit 1'} ;;
  *) exit 1 ;;
esac'''

    def gh_created(self):
        """The `issue create` gh got: its args and the body, or None."""
        log = os.path.join(self.tmp.name, "gh")
        if not os.path.exists(log + ".args"):
            return None
        with open(log + ".args") as a, open(log + ".body") as b:
            return a.read().split("\n")[:-1], b.read()

    def report(self, *args, info=None, input="", gh=None):
        self.write(os.path.join(self.tools, ".version"), "85-1760000000-0.1.0\n")
        self.start_app({"report-info": info or self.PIXEL, "open-url": {"ok": True}})
        path = self.fake_commands(gh=gh or self.GH_SIGNED_OUT)
        return self.mynx("report", *args, input=input, env={"TZ": "UTC", "PATH": path})

    def test_report_sends_it_with_gh_when_signed_in(self):
        run = self.report("The tab froze", input="y\n", gh=self.fake_gh())
        self.assertEqual(run.returncode, 0, run.stderr)
        args, body = self.gh_created()
        self.assertEqual(args, ["issue", "create", "--repo", "est4s/mynx", "--title", "The tab froze",
                                "--body-file", "-"])
        self.assertEqual(body,
                         "### What happened\n\nThe tab froze\n\n### App and phone\n\n```text\n"
                         "mynx 0.1.0 (build 85)\nAndroid 16 (SDK 36), Google Pixel 10\n\n"
                         "Last crash, 2025-10-09 08:53 UTC:\n"
                         "java.lang.IllegalStateException: boom\n\tat X.y(X.kt:1)\n```\n\n"
                         "<!-- mynx report -->\n")
        self.assertIn("Sent: https://github.com/est4s/mynx/issues/7", run.stdout)
        self.assertIsNone(self.opened())

    def test_report_with_gh_says_who_sends_it_and_asks(self):
        run = self.report("The tab froze", input="n\n", gh=self.fake_gh())
        text = " ".join(run.stdout.split())
        self.assertIn("This sends it as a new issue on GitHub (github.com/est4s/mynx) as @est4s", text)
        self.assertIn("Send it? [y/N]", text)
        self.assertIn("Nothing was sent.", text)
        self.assertIsNone(self.gh_created())
        self.assertIsNone(self.opened())

    def test_report_with_gh_keeps_a_long_crash_whole(self):
        crash = "java.lang.Error: deep\n" + "".join(f"\tat a.b.C{i}.method(C{i}.kt:{i})\n" for i in range(300))
        self.report("x", info=dict(self.PIXEL, crash=crash), input="y\n", gh=self.fake_gh())
        body = self.gh_created()[1]
        self.assertIn("C299.method", body)
        self.assertNotIn("cut to fit", body)

    def test_report_offers_the_browser_when_gh_fails(self):
        run = self.report("The tab froze", input="y\ny\n", gh=self.fake_gh(create="fail"))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("HTTP 502", run.stdout + run.stderr)
        self.assertIn("Open it in the browser instead? [y/N]", run.stdout)
        self.assertEqual(self.opened()["title"], "The tab froze")

    def test_report_json_sends_nothing_with_gh(self):
        run = self.report("The tab froze", "--json", gh=self.fake_gh())
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIsNone(self.gh_created())

    def opened(self):
        urls = [r[1] for r in self.app.requests if r[0] == "open-url"]
        if not urls:
            return None
        self.assertEqual(len(urls), 1)
        url = urllib.parse.urlsplit(urls[0])
        self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", "https://github.com/est4s/mynx/issues/new")
        return dict(urllib.parse.parse_qsl(url.query))

    def test_report_shows_it_all_then_opens_github(self):
        run = self.report("The tab froze", input="y\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        for text in ("The tab froze", "mynx 0.1.0 (build 85)", "Android 16 (SDK 36)",
                     "Google Pixel 10", "Last crash, 2025-10-09 08:53",
                     "IllegalStateException: boom", "\tat X.y(X.kt:1)"):
            self.assertIn(text, run.stdout)
        self.assertEqual(self.opened(), {
            "template": "app-report.yml", "title": "The tab froze", "what": "The tab froze",
            "details": "mynx 0.1.0 (build 85)\nAndroid 16 (SDK 36), Google Pixel 10\n\n"
                       "Last crash, 2025-10-09 08:53 UTC:\n"
                       "java.lang.IllegalStateException: boom\n\tat X.y(X.kt:1)"})

    def test_report_asks_before_anything_leaves_the_phone(self):
        run = self.report("The tab froze", input="n\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("[y/N]", run.stdout)
        self.assertIn("Nothing was sent.", run.stdout)
        self.assertIsNone(self.opened())

    def test_report_with_no_answer_sends_nothing(self):
        run = self.report("The tab froze", input="")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIsNone(self.opened())

    def test_report_says_where_it_goes(self):
        text = " ".join(self.report("x", input="n\n").stdout.split())
        self.assertIn("new issue on GitHub (github.com/est4s/mynx)", text)
        self.assertIn("Nothing is sent until you submit it there, with your own GitHub account", text)

    def test_report_asks_what_went_wrong(self):
        run = self.report(input="The tab froze\nwhen I turned the phone\n\ny\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("What went wrong?", run.stdout)
        found = self.opened()
        self.assertEqual(found["what"], "The tab froze\nwhen I turned the phone")
        self.assertEqual(found["title"], "The tab froze")

    def test_report_needs_something_to_say(self):
        run = self.report(input="\n")
        self.assertEqual(run.returncode, 2)
        self.assertIn("nothing to report", run.stderr)
        self.assertIsNone(self.opened())

    def test_report_title_is_short(self):
        run = self.report("word " * 30, input="y\n")
        title = self.opened()["title"]
        self.assertLessEqual(len(title), 60)
        self.assertTrue(title.endswith("…"))

    def test_report_with_no_crash(self):
        run = self.report("x", info=dict(self.PIXEL, crash=None, crash_time=None), input="y\n")
        self.assertNotIn("crash", run.stdout.lower())
        self.assertEqual(self.opened()["details"], "mynx 0.1.0 (build 85)\nAndroid 16 (SDK 36), Google Pixel 10")

    def test_report_can_leave_the_crash_out(self):
        run = self.report("x", "--no-crash", input="y\n")
        self.assertNotIn("boom", run.stdout)
        self.assertNotIn("crash", self.opened()["details"].lower())

    def test_report_names_the_phone_once(self):
        info = dict(self.PIXEL, maker="samsung", model="samsung SM-S921B", crash=None)
        self.report("x", info=info, input="y\n")
        self.assertIn("Android 16 (SDK 36), samsung SM-S921B\n", self.opened()["details"] + "\n")

    def test_report_cuts_a_long_crash_to_fit_the_link(self):
        crash = "java.lang.Error: deep\n" + "".join(f"\tat a.b.C{i}.method(C{i}.kt:{i})\n" for i in range(300))
        run = self.report("x", info=dict(self.PIXEL, crash=crash), input="y\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        url = [r[1] for r in self.app.requests if r[0] == "open-url"][0]
        self.assertLessEqual(len(url), 8000)
        details = self.opened()["details"]
        self.assertIn("java.lang.Error: deep\n\tat a.b.C0.method", details)
        self.assertTrue(details.endswith("(cut to fit the link)"), details[-80:])

    def test_report_json_gives_the_report_and_sends_nothing(self):
        run = self.report("The tab froze", "--json")
        self.assertEqual(run.returncode, 0, run.stderr)
        answer = json.loads(run.stdout)
        self.assertEqual(answer["title"], "The tab froze")
        self.assertIn("IllegalStateException", answer["details"])
        self.assertTrue(answer["url"].startswith("https://github.com/est4s/mynx/issues/new?template=app-report.yml"))
        self.assertIsNone(self.opened())

    def test_report_json_needs_the_text(self):
        run = self.report("--json")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx report", json.loads(run.stdout)["error"])

    # --- github --------------------------------------------------------------

    def fake_github(self, signed_in=None, installed=True, login_fails=False, name="Mona Lisa"):
        """A PATH with bash and fake gh and git (git runs the real one, so
        `git config --global` writes $HOME/.gitconfig). Not installed, an
        apt-get that installs them. gh's account is in tmp/gh-login."""
        state = os.path.join(self.tmp.name, "gh-login")
        if signed_in:
            self.write(state, signed_in + "\n")
        user = ('{"id": 42, "login": "%s", "name": ' + (f'"{name}"' if name else "null") + '}')
        gh = f'''
state={state}
case "$1 $2" in
  "api user")
    [ -s "$state" ] || {{ echo "You are not logged into any GitHub hosts." >&2; exit 1; }}
    read login < "$state"
    if [ "$3" = --jq ]; then echo "$login"; else printf '{user}\\n' "$login"; fi ;;
  "auth login")
    echo "$@" > {state}.args
    printf '\\033[0;33m!\\033[0m First copy your one-time code: \\033[0;1;39mAB12-CD34\\033[0m\\r\\n'
    printf 'Press Enter to open github.com in your browser... '
    read enter
    {'exit 1' if login_fails else 'echo octocat > "$state"; echo "Logged in as octocat"'} ;;
  "auth setup-git") echo done > {state}.setup-git ;;
  *) exit 1 ;;
esac'''
        git = 'exec /usr/bin/git "$@"'
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir, exist_ok=True)
        for tool in ("bash", "python3"):
            with contextlib.suppress(FileExistsError):
                os.symlink(shutil.which(tool), os.path.join(bin_dir, tool))
        if installed:
            self.fake_commands(gh=gh, git=git)
        else:
            self.write(os.path.join(self.tmp.name, "gh.src"), "#!/bin/sh\n" + gh + "\n")
            self.write(os.path.join(self.tmp.name, "git.src"), "#!/bin/sh\n" + git + "\n")
            self.fake_commands(**{"apt-get": f'''
echo "ran apt-get $*"
[ "$1" = install ] || exit 0
while read -r line; do echo "$line"; done < {self.tmp.name}/gh.src > {bin_dir}/gh
while read -r line; do echo "$line"; done < {self.tmp.name}/git.src > {bin_dir}/git
{shutil.which("chmod")} +x {bin_dir}/gh {bin_dir}/git'''})
        return bin_dir

    def github(self, *args, input="", path=None):
        if not self.app:
            self.start_app({"clipboard-set": {"ok": True}})
        return self.mynx("github", *args, input=input, env={"PATH": path or self.fake_github()})

    def git_config(self, key):
        run = subprocess.run(["git", "config", "--global", key], capture_output=True, text=True,
                             env={"HOME": self.home, "PATH": "/usr/bin:/bin"})
        return run.stdout.strip() or None

    def gh_state(self, name):
        path = os.path.join(self.tmp.name, "gh-login" + name)
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return f.read().strip()

    def test_github_signs_in_copies_the_code_and_sets_up_git(self):
        run = self.github(input="\n")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.app.requests, [["clipboard-set", "AB12-CD34"]])
        self.assertIn("AB12-CD34", run.stdout)
        self.assertIn("copied", run.stdout)
        self.assertEqual(self.gh_state(".args"),
                         "auth login --web --hostname github.com --git-protocol https")
        self.assertEqual(self.git_config("user.name"), "Mona Lisa")
        self.assertEqual(self.git_config("user.email"), "42+octocat@users.noreply.github.com")
        self.assertEqual(self.gh_state(".setup-git"), "done")
        summary = run.stdout.split("Logged in as octocat")[1]
        self.assertIn("GitHub     signed in as @octocat", summary)
        self.assertIn("git name   Mona Lisa", summary)
        self.assertIn("git email  42+octocat@users.noreply.github.com", summary)

    def test_github_points_git_at_gh_before_signing_in(self):
        # Then gh doesn't ask "Authenticate Git with your GitHub credentials?"
        self.github(input="\n")
        run = subprocess.run(["git", "config", "--global", "--get-all", "credential.https://github.com.helper"],
                             capture_output=True, text=True, env={"HOME": self.home, "PATH": "/usr/bin:/bin"})
        self.assertEqual(run.stdout, "\n!gh auth git-credential\n")

    def test_github_names_git_after_the_login_when_the_account_has_no_name(self):
        run = self.github(input="\n", path=self.fake_github(name=None))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.git_config("user.name"), "octocat")

    def test_github_signed_in_asks_to_switch_and_keeps_the_account(self):
        run = self.github(input="n\n", path=self.fake_github(signed_in="est4s"))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Signed in to GitHub as @est4s. Switch to another account? [y/N]", run.stdout)
        self.assertIsNone(self.gh_state(".args"))
        self.assertEqual(self.app.seen, [])
        self.assertEqual(self.git_config("user.email"), "42+est4s@users.noreply.github.com")
        self.assertIn("signed in as @est4s", run.stdout)

    def test_github_signed_in_switches_accounts(self):
        run = self.github(input="y\n\n", path=self.fake_github(signed_in="est4s"))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIsNotNone(self.gh_state(".args"))
        self.assertEqual(self.git_config("user.email"), "42+octocat@users.noreply.github.com")

    def test_github_asks_before_replacing_git_identity(self):
        self.write(os.path.join(self.home, ".gitconfig"), "[user]\n\tname = Me\n\temail = me@example.com\n")
        run = self.github(input="n\nn\n", path=self.fake_github(signed_in="est4s"))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        text = " ".join(run.stdout.split())
        self.assertIn("git commits are signed Me <me@example.com>", text)
        self.assertIn("Change them to Mona Lisa <42+est4s@users.noreply.github.com>? [y/N]", text)
        self.assertEqual(self.git_config("user.email"), "me@example.com")
        self.assertIn("git email  me@example.com", run.stdout)

    def test_github_replaces_git_identity_when_asked(self):
        self.write(os.path.join(self.home, ".gitconfig"), "[user]\n\tname = Me\n\temail = me@example.com\n")
        self.github(input="n\ny\n", path=self.fake_github(signed_in="est4s"))
        self.assertEqual(self.git_config("user.name"), "Mona Lisa")
        self.assertEqual(self.git_config("user.email"), "42+est4s@users.noreply.github.com")

    def test_github_doesnt_ask_when_git_identity_already_matches(self):
        self.write(os.path.join(self.home, ".gitconfig"),
                   "[user]\n\tname = Mona Lisa\n\temail = 42+est4s@users.noreply.github.com\n")
        run = self.github(input="n\n", path=self.fake_github(signed_in="est4s"))
        self.assertNotIn("Change them", run.stdout)

    def test_github_installs_git_and_gh_asking_first(self):
        run = self.github(input="y\n\n", path=self.fake_github(installed=False))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        before = run.stdout.split("Install them? [y/N]")[0]
        self.assertIn("apt-get install -y git gh", before)
        self.assertNotIn("ran apt-get", before)
        self.assertIn("ran apt-get update", run.stdout)
        self.assertIn("ran apt-get install -y git gh", run.stdout)
        self.assertEqual(self.git_config("user.name"), "Mona Lisa")

    def test_github_installs_nothing_when_told_no(self):
        run = self.github(input="n\n", path=self.fake_github(installed=False))
        self.assertEqual(run.returncode, 1)
        self.assertNotIn("ran apt-get", run.stdout)
        self.assertIn("Nothing was installed.", run.stdout)

    def test_github_stops_when_signing_in_fails(self):
        run = self.github(input="\n", path=self.fake_github(login_fails=True))
        self.assertEqual(run.returncode, 2)
        self.assertIn("signing in to GitHub didn't work", run.stderr)
        self.assertIsNone(self.git_config("user.name"))

    def test_github_status(self):
        self.write(os.path.join(self.home, ".gitconfig"), "[user]\n\tname = Me\n")
        run = self.github("status", path=self.fake_github(signed_in="est4s"))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "GitHub     signed in as @est4s\ngit name   Me\ngit email  (not set)\n")
        self.assertIsNone(self.gh_state(".args"))

    def test_github_status_without_gh(self):
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir)
        os.symlink(shutil.which("python3"), os.path.join(bin_dir, "python3"))
        run = self.github("status", path=bin_dir)
        self.assertEqual(run.stdout, "GitHub     gh isn't installed (mynx github sets it up)\n"
                                     "git name   (git isn't installed)\ngit email  (git isn't installed)\n")

    def test_github_status_json(self):
        self.write(os.path.join(self.home, ".gitconfig"), "[user]\n\tname = Me\n")
        run = self.github("status", "--json", path=self.fake_github(signed_in="est4s"))
        self.assertEqual(json.loads(run.stdout), {"ok": True, "gh": True, "git": True, "login": "est4s",
                                                  "name": "Me", "email": None})

    def test_github_setup_refuses_json_and_unknown_words(self):
        path = self.fake_github()
        for args in (["--json"], ["now"]):
            run = self.github(*args, path=path)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("mynx github [status] [--yes]", run.stdout + run.stderr)

    # --- open --------------------------------------------------------------

    def test_open_hands_a_link_to_the_app(self):
        self.start_app({"open-url": {"ok": True}})
        run = self.mynx("open", "https://claude.ai/login")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.app.requests, [["open-url", "https://claude.ai/login"]])

    def test_open_says_why_it_failed(self):
        self.start_app({"open-url": {"ok": False, "error": "only http and https links open: ftp://x"}})
        run = self.mynx("open", "ftp://x")
        self.assertEqual(run.returncode, 2)
        self.assertIn("only http and https", run.stderr)
        self.assertEqual(self.app.requests, [["open-url", "ftp://x"]])

    def test_open_needs_one_link_or_file(self):
        for args in ([], ["a", "b"], ["a.txt", "--with"], ["a.txt", "--with", "vlc"], ["a.txt", "--bogus"]):
            run = self.mynx("open", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx open URL | FILE [--with mynx|android] [--edit]", run.stderr, args)

    def test_open_a_link_takes_no_file_options(self):
        run = self.mynx("open", "https://example.com", "--edit")
        self.assertEqual(run.returncode, 2)
        self.assertIn("--with and --edit are for files", run.stderr)

    OPENED = {"ok": True, "with": "mynx", "kind": "code"}

    def test_open_a_file_without_a_terminal_follows_the_setting(self):
        self.start_app({"open-file": self.OPENED})
        run = self.mynx("open", "src/main.py", cwd=self.tmp.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "")
        path = os.path.join(os.path.realpath(self.tmp.name), "src", "main.py")
        self.assertEqual(self.app.requests, [["open-file", path, "default", "0"]])

    def test_open_a_file_with_an_app_and_to_edit(self):
        self.start_app({"open-file": self.OPENED})
        run = self.mynx("open", "/root/notes.md", "--with", "android", "--edit")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.app.requests, [["open-file", "/root/notes.md", "android", "1"]])

    def test_open_a_file_link(self):
        self.start_app({"open-file": self.OPENED})
        self.mynx("open", "file:///root/my%20notes.md")
        self.assertEqual(self.app.requests, [["open-file", "/root/my notes.md", "default", "0"]])

    def test_open_a_file_as_json(self):
        self.start_app({"open-file": self.OPENED})
        run = self.mynx("open", "/root/main.py", "--json")
        self.assertEqual(json.loads(run.stdout), self.OPENED)

    def test_open_a_missing_file_says_so(self):
        self.start_app({"open-file": {"ok": False, "error": "no such file: /root/gone.txt"}})
        run = self.mynx("open", "/root/gone.txt")
        self.assertEqual(run.returncode, 2)
        self.assertIn("no such file: /root/gone.txt", run.stderr)

    def open_in_terminal(self, *args, answer=None):
        """Runs mynx open with a terminal on stdin and stdout, answering its question; gives what it showed."""
        import pty
        main, side = pty.openpty()
        environ = {"PATH": os.environ["PATH"], "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1"}
        proc = subprocess.Popen(["python3", MYNX, "open", *args], stdin=side, stdout=side, stderr=side, env=environ)
        os.close(side)
        shown = b""
        deadline = time.monotonic() + 20
        while proc.poll() is None or not shown.endswith(b"\n") and time.monotonic() < deadline:
            try:
                chunk = os.read(main, 1024)
            except OSError:
                break
            if not chunk:
                break
            shown += chunk
            if answer is not None and b"Choose [" in shown:
                os.write(main, answer.encode() + b"\n")
                answer = None
            self.assertLess(time.monotonic(), deadline, shown)
        proc.wait(timeout=20)
        os.close(main)
        return proc.returncode, shown.decode().replace("\r\n", "\n")

    def test_open_in_a_terminal_asks_enter_taking_the_setting(self):
        self.start_app({"open-file-kind": {"ok": True, "kind": "markdown", "with": "mynx"},
                        "open-file": {"ok": True, "with": "mynx", "kind": "markdown"}})
        code, shown = self.open_in_terminal("/root/notes.md", answer="")
        self.assertEqual(code, 0, shown)
        self.assertIn("Open notes.md with:\n  1) mynx's Markdown viewer (default)\n  2) another Android app\nChoose [1]:",
                      shown)
        self.assertEqual(self.app.requests, [["open-file-kind", "/root/notes.md"],
                                             ["open-file", "/root/notes.md", "mynx", "0"]])

    def test_open_in_a_terminal_can_pick_the_other(self):
        self.start_app({"open-file-kind": {"ok": True, "kind": "audio", "with": "android"},
                        "open-file": {"ok": True, "with": "mynx", "kind": "audio"}})
        code, shown = self.open_in_terminal("/root/song.mp3", "--edit", answer="1")
        self.assertIn("  1) mynx's audio player\n  2) another Android app (default)\nChoose [2]:", shown)
        self.assertEqual(self.app.requests[-1], ["open-file", "/root/song.mp3", "mynx", "1"])

    def assert_viewer_named(self, kind, path, viewer):
        self.start_app({"open-file-kind": {"ok": True, "kind": kind, "with": "mynx"},
                        "open-file": {"ok": True, "with": "mynx", "kind": kind}})
        code, shown = self.open_in_terminal(path, answer="")
        self.assertIn(f"  1) {viewer} (default)\n", shown)

    def test_open_in_a_terminal_names_the_pdf_viewer(self):
        self.assert_viewer_named("pdf", "/root/a.pdf", "mynx's PDF viewer")

    def test_open_in_a_terminal_names_the_page_viewer(self):
        self.assert_viewer_named("html", "/root/site/index.html", "mynx's page viewer")

    def test_open_in_a_terminal_doesnt_ask_for_a_file_mynx_cant_view(self):
        self.start_app({"open-file-kind": {"ok": True, "kind": None, "with": "android"},
                        "open-file": {"ok": True, "with": "android", "kind": None}})
        code, shown = self.open_in_terminal("/root/app.apk")
        self.assertEqual(code, 0, shown)
        self.assertIn("app.apk opens with another Android app", shown)
        self.assertNotIn("Choose", shown)
        self.assertEqual(self.app.requests[-1], ["open-file", "/root/app.apk", "default", "0"])

    def test_open_in_a_terminal_with_a_choice_doesnt_ask(self):
        self.start_app({"open-file": self.OPENED})
        code, shown = self.open_in_terminal("/root/main.py", "--with", "mynx")
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.app.requests, [["open-file", "/root/main.py", "mynx", "0"]])

    # --- update ---------------------------------------------------------------

    AVAILABLE = {"ok": True, "current": "0.1.0", "latest": "0.2.0", "available": True, "tag": "v0.2.0",
                 "notes": "## What's new\n- Updates", "size": 2621440, "published": 1791462600000}
    INSTALLED = {"ok": True, "_lines": [{"bytes": 0, "total": 2621440}, {"bytes": 2621440, "total": 2621440}],
                 "version": "0.2.0", "bytes": 2621440}

    def test_update_when_up_to_date(self):
        for latest in ("0.1.0", None):
            self.start_app({"update-check": {"ok": True, "current": "0.1.0", "latest": latest, "available": False}})
            run = self.mynx("update")
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout, "mynx 0.1.0 is up to date.\n")
            self.assertEqual(self.app.seen, ["update-check"])
            self.app.stop.set()
            self.app.thread.join()

    def test_update_check_only_says_what_is_available(self):
        self.start_app({"update-check": self.AVAILABLE})
        run = self.mynx("update", "--check")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "mynx 0.2.0 is available (you have 0.1.0).\n")
        self.assertEqual(self.app.seen, ["update-check"])

    def test_update_shows_the_notes_and_asks(self):
        self.start_app({"update-check": self.AVAILABLE, "update-install": self.INSTALLED})
        run = self.mynx("update", input="n\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("mynx 0.2.0 is available (you have 0.1.0).", run.stdout)
        self.assertIn("What's new\n• Updates", run.stdout)
        self.assertIn("2.5 MB", run.stdout)
        self.assertIn("Download and install it? [y/N]", run.stdout)
        self.assertIn("Nothing was changed.", run.stdout)
        self.assertEqual(self.app.seen, ["update-check"])

    def test_update_downloads_and_opens_the_installer(self):
        self.start_app({"update-check": self.AVAILABLE, "update-install": self.INSTALLED})
        run = self.mynx("update", input="y\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.app.requests, [["update-check"], ["update-install", "0.2.0"]])
        self.assertIn("Downloading", run.stderr)
        self.assertIn("Android's installer is open: tap Update.", run.stdout)

    def test_update_yes_skips_the_question(self):
        self.start_app({"update-check": self.AVAILABLE, "update-install": self.INSTALLED})
        run = self.mynx("update", "--yes")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotIn("[y/N]", run.stdout)
        self.assertEqual(self.app.seen, ["update-check", "update-install"])

    def test_update_json(self):
        self.start_app({"update-check": self.AVAILABLE, "update-install": self.INSTALLED})
        run = self.mynx("update", "--check", "--json")
        self.assertEqual(json.loads(run.stdout), self.AVAILABLE)
        run = self.mynx("update", "--yes", "--json")
        self.assertEqual(json.loads(run.stdout), {"ok": True, "version": "0.2.0", "bytes": 2621440})
        run = self.mynx("update", "--json")
        self.assertEqual(run.returncode, 2)
        self.assertIn("--json needs --check or --yes", json.loads(run.stdout)["error"])

    def test_update_says_what_went_wrong(self):
        self.start_app({"update-check": self.AVAILABLE,
                        "update-install": {"ok": False, "error": "the download failed: sha256 doesn't match"}})
        run = self.mynx("update", "--yes")
        self.assertEqual(run.returncode, 2)
        self.assertIn("mynx: the download failed: sha256 doesn't match", run.stderr)

    def test_update_usage(self):
        for args in [("now",), ("--fast",)]:
            run = self.mynx("update", *args)
            self.assertEqual(run.returncode, 2)
            self.assertIn("usage: mynx update [--check] [--yes]", run.stderr)

    # --- android-sdk ---------------------------------------------------------

    def android_sdk(self, *args, tools=(), stdin="", apt="echo ran apt-get $*"):
        """mynx android-sdk with only [tools] of the build's commands on the PATH."""
        path = self.fake_commands(**{"apt-get": apt}, **{tool: "true" for tool in tools})
        bin_dir = path.split(":")[0]
        return self.mynx("android-sdk", *args, input=stdin, env={"PATH": bin_dir + ":" + self.python_dir()})

    def python_dir(self):
        # Only python3, so the machine's own aapt or javac can't count.
        folder = os.path.join(self.tmp.name, "python")
        if not os.path.exists(folder):
            os.makedirs(folder)
            os.symlink(shutil.which("python3"), os.path.join(folder, "python3"))
            os.symlink(shutil.which("sh"), os.path.join(folder, "sh"))
            os.symlink(shutil.which("bash"), os.path.join(folder, "bash"))
        return folder

    def sdk_files(self):
        for path in ("androidsdk/r8.jar", "androidsdk/android-34/android.jar"):
            self.write(os.path.join(self.home, path), "jar")

    def test_android_sdk_status_says_what_is_missing(self):
        run = self.android_sdk(tools=["javac"])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), [
            f"Android SDK: not set up (mynx android-sdk install sets it up)",
            "  aapt         not installed",
            "  zipalign     not installed",
            "  apksigner    not installed",
            "  javac        installed",
            "  r8.jar       not downloaded",
            "  android.jar  not downloaded",
        ])

    def test_android_sdk_status_when_ready(self):
        self.sdk_files()
        run = self.android_sdk(tools=["aapt", "zipalign", "apksigner", "javac"])
        lines = run.stdout.splitlines()
        self.assertEqual(lines[0], "Android SDK: ready")
        self.assertIn(f"  android.jar  {self.home}/androidsdk/android-34/android.jar", lines)

    def test_android_sdk_status_as_json(self):
        run = self.android_sdk("status", "--json", tools=["javac"])
        answer = json.loads(run.stdout)
        self.assertEqual(answer["ok"], True)
        self.assertEqual(answer["ready"], False)
        self.assertEqual(answer["folder"], os.path.join(self.home, "androidsdk"))
        self.assertEqual(answer["tools"]["javac"], True)
        self.assertEqual(answer["files"], {"r8.jar": None, "android.jar": None})

    def test_android_sdk_install_shows_what_it_does_and_asks_first(self):
        run = self.android_sdk("install", stdin="n\n", tools=["javac"])
        before, after = run.stdout.split("Set it up?")
        self.assertIn("  apt-get update\n  apt-get install -y aapt zipalign apksigner\n", before)
        self.assertIn("r8.jar (17.4 MB) from https://dl.google.com/android/maven2/", before)
        self.assertIn("android.jar (out of a 60.3 MB zip) from "
                      "https://dl.google.com/android/repository/platform-34-ext7_r03.zip\n", before)
        self.assertNotIn("ran apt-get", run.stdout)
        self.assertIn("Nothing was changed.", after)
        self.assertEqual(run.returncode, 1)
        self.assertFalse(os.path.exists(os.path.join(self.home, "androidsdk")))

    def test_android_sdk_install_only_downloads_when_the_tools_are_there(self):
        self.write(os.path.join(self.home, "androidsdk/r8.jar"), "jar")
        run = self.android_sdk("install", stdin="n\n", tools=["aapt", "zipalign", "apksigner", "javac"])
        self.assertNotIn("apt-get", run.stdout)
        self.assertNotIn("r8.jar (", run.stdout)
        self.assertIn("android.jar (out of", run.stdout)

    def test_android_sdk_install_when_ready_changes_nothing(self):
        self.sdk_files()
        run = self.android_sdk("install", tools=["aapt", "zipalign", "apksigner", "javac"])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines()[0], "Android SDK: ready")
        self.assertNotIn("apt-get", run.stdout)

    def test_android_sdk_install_stops_when_apt_fails(self):
        self.sdk_files()
        run = self.android_sdk("install", "--yes", tools=["javac"], apt="exit 100")
        self.assertEqual(run.returncode, 2)
        self.assertIn("'apt-get update' failed (exit 100)", run.stderr)

    def test_android_sdk_usage(self):
        for args in (["install", "--now"], ["frobnicate"], ["install", "--json"]):
            run = self.android_sdk(*args)
            self.assertEqual(run.returncode, 2, args)
            # With --json, the error is the JSON answer on stdout.
            self.assertIn("usage: mynx android-sdk [status] | install [--yes]", run.stderr + run.stdout)

    # --- install-apk ---------------------------------------------------------

    def test_install_apk_sends_the_full_path(self):
        self.start_app({"install-apk": {"ok": True}})
        run = self.mynx("install-apk", "app.apk", cwd=self.tmp.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Installer opened on the phone.\n")
        self.assertEqual(self.app.requests, [["install-apk", os.path.join(self.tmp.name, "app.apk")]])

    # --- vibrate and clipboard --------------------------------------------

    def test_vibrate_for_the_default_or_a_given_time(self):
        self.start_app({"vibrate": {"ok": True}})
        self.assertEqual(self.mynx("vibrate").returncode, 0)
        run = self.mynx("vibrate", "50")
        self.assertEqual((run.returncode, run.stdout), (0, ""))
        self.assertEqual(self.app.requests, [["vibrate"], ["vibrate", "50"]])

    def test_vibrate_takes_one_time_at_most(self):
        self.assertIn("usage: mynx vibrate [MS]", self.mynx("vibrate", "1", "2").stderr)

    def test_vibrate_at_a_strength(self):
        self.start_app({"vibrate": {"ok": True}})
        self.assertEqual(self.mynx("vibrate", "50", "--strength", "40").returncode, 0)
        self.assertEqual(self.mynx("vibrate", "--strength", "40").returncode, 0)
        self.assertEqual(self.app.requests, [["vibrate", "50", "strength=40"], ["vibrate", "strength=40"]])

    def test_vibrate_effect_wave_and_chain_wait_quietly(self):
        self.start_app({"vibrate-effect": {"ok": True, "ms": 150}, "vibrate-wave": {"ok": True, "ms": 600},
                        "vibrate-chain": {"ok": True, "ms": 932}})
        for args in [("effect", "double-click"), ("wave", "200", "100@0", "300@50"),
                     ("chain", "click", "thud@50+100")]:
            run = self.mynx("vibrate", *args)
            self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", ""), args)
        self.assertEqual(self.app.requests, [["vibrate-effect", "double-click"],
                                             ["vibrate-wave", "200", "100@0", "300@50"],
                                             ["vibrate-chain", "click", "thud@50+100"]])
        self.assertEqual(json.loads(self.mynx("vibrate", "effect", "click", "--json").stdout), {"ok": True, "ms": 150})

    def test_vibrate_wave_repeats_until_ctrl_c(self):
        self.start_app({"vibrate-wave": {"ok": True, "_lines": [], "_hold": True}})
        proc = self.popen("vibrate", "wave", "100", "--repeat", "100@0")
        self.wait_for_request()
        time.sleep(0.2)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, out, err), (0, "", "Vibrating: Ctrl+C stops\n"))
        self.assertTrue(self.app.cancelled)
        self.assertEqual(self.app.requests, [["vibrate-wave", "100", "100@0", "repeat"]])

    def test_vibrate_chain_stops_on_ctrl_c(self):
        self.start_app({"vibrate-chain": {"ok": True, "_lines": [], "_hold": True}})
        proc = self.popen("vibrate", "chain", "slow-rise")
        self.wait_for_request()
        time.sleep(0.2)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, out, err), (130, "", ""))
        self.assertTrue(self.app.cancelled)

    def test_vibrate_list_says_what_the_phone_can_do(self):
        answer = {"ok": True, "amplitude_control": True,
                  "effects": {"click": True, "double-click": True, "tick": False, "heavy-click": None},
                  "primitives": {"click": {"supported": True, "ms": 12}, "thud": {"supported": True, "ms": None},
                                 "spin": {"supported": False, "ms": None}}}
        self.start_app({"vibrate-list": answer})
        run = self.mynx("vibrate", "list")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), [
            "Strength control: yes",
            "Effects:",
            "  click         yes",
            "  double-click  yes",
            "  tick          no",
            "  heavy-click   unknown",
            "Chain primitives:",
            "  click         yes, 12 ms",
            "  thud          yes",
            "  spin          no",
        ])
        self.assertEqual(json.loads(self.mynx("vibrate", "list", "--json").stdout), answer)

    def test_vibrate_stop(self):
        self.start_app({"vibrate-stop": {"ok": True}})
        run = self.mynx("vibrate", "stop")
        self.assertEqual((run.returncode, run.stdout), (0, ""))
        self.assertEqual(self.app.requests, [["vibrate-stop"]])

    def test_vibrate_says_what_the_phone_lacks(self):
        error = "this phone has no spin; mynx vibrate list shows what it has"
        self.start_app({"vibrate-chain": {"ok": False, "error": error}})
        run = self.mynx("vibrate", "chain", "spin")
        self.assertEqual((run.returncode, run.stderr), (2, f"mynx: {error}\n"))

    def test_vibrate_usage(self):
        for args in [("1", "2"), ("--strength",), ("1", "--loud"), ("effect",), ("effect", "a", "b"), ("wave",),
                     ("wave", "--repeat"), ("chain",), ("list", "x"), ("stop", "now")]:
            run = self.mynx("vibrate", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx vibrate [MS] [--strength PCT] | effect NAME", run.stderr, args)

    def test_clipboard_get_prints_the_text_as_it_is(self):
        self.start_app({"clipboard-get": {"ok": True, "text": "two\nlines"}})
        run = self.mynx("clipboard", "get")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "two\nlines")
        self.assertEqual(self.mynx("clipboard", "get", "--json").stdout, '{"ok": true, "text": "two\\nlines"}\n')

    def test_clipboard_get_says_why_it_couldnt(self):
        self.start_app({"clipboard-get": {"ok": False, "error": "the app must be on screen to read the clipboard"}})
        run = self.mynx("clipboard", "get")
        self.assertEqual(run.returncode, 2)
        self.assertIn("the app must be on screen", run.stderr)

    def test_clipboard_set_sends_the_words_encoded(self):
        self.start_app({"clipboard-set": {"ok": True}})
        run = self.mynx("clipboard", "set", "50%", "off", "+", "é")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Copied 11 characters\n")
        self.assertEqual(self.app.requests, [["clipboard-set", "50%25%20off%20%2B%20%C3%A9"]])

    def test_clipboard_set_reads_stdin_line_breaks_and_all(self):
        self.start_app({"clipboard-set": {"ok": True}})
        run = self.mynx("clipboard", "set", input="a\nb\r\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.app.requests, [["clipboard-set", "a%0Ab%0D%0A"]])

    def test_clipboard_needs_get_or_set(self):
        for args in [("clipboard",), ("clipboard", "paste"), ("clipboard", "get", "x")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx clipboard get | set [TEXT]", run.stderr)

    # --- location -----------------------------------------------------------

    FIX = {"latitude": 60.1695213, "longitude": 24.9354471, "accuracy": 12.3, "altitude": 21, "speed": None,
           "bearing": None, "provider": "network", "time": 1791177403145}

    def test_location_prints_one_fix(self):
        self.start_app({"location": {"ok": True, "location": self.FIX}})
        run = self.mynx("location", env={"TZ": "UTC"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "60.1695213, 24.9354471 ±12 m network 05:16:43\n")
        self.assertEqual(self.app.requests, [["location"]])
        run = self.mynx("location", "--json")
        self.assertEqual(json.loads(run.stdout), {"ok": True, "location": self.FIX})

    def test_location_leaves_out_an_unknown_accuracy(self):
        self.start_app({"location": {"ok": True, "location": dict(self.FIX, accuracy=None)}})
        self.assertEqual(self.mynx("location", env={"TZ": "UTC"}).stdout, "60.1695213, 24.9354471 network 05:16:43\n")

    def test_location_options(self):
        self.start_app({"location": {"ok": True, "location": self.FIX},
                        "location-stream": {"ok": True, "_lines": []}})
        self.assertEqual(self.mynx("location", "--gps", "--timeout", "120").returncode, 0)
        self.assertEqual(self.mynx("location", "--stream", "--every", "2", "--gps").returncode, 0)
        self.assertEqual(self.app.requests, [["location", "gps", "timeout=120"],
                                             ["location-stream", "interval=2", "gps"]])

    def test_location_stream_prints_a_line_per_fix(self):
        second = dict(self.FIX, provider="gps", time=1791177408145)
        self.start_app({"location-stream": {"ok": True, "_lines": [self.FIX, second]}})
        run = self.mynx("location", "--stream", env={"TZ": "UTC"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "60.1695213, 24.9354471 ±12 m network 05:16:43\n"
                                     "60.1695213, 24.9354471 ±12 m gps 05:16:48\n")
        run = self.mynx("location", "--stream", "--json")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()], [self.FIX, second])

    def test_location_stream_stops_quietly_on_ctrl_c(self):
        self.start_app({"location-stream": {"ok": True, "_lines": [self.FIX], "_hold": True}})
        environ = {"PATH": os.environ["PATH"], "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1"}
        proc = subprocess.Popen(["python3", MYNX, "location", "--stream"], env=environ, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertIn("network", proc.stdout.readline())
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, err), (0, ""))
        self.assertTrue(self.app.cancelled)

    def test_location_says_why_there_is_no_fix(self):
        self.start_app({"location": {"ok": False, "error": "no fix within 60 s"}})
        run = self.mynx("location")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: no fix within 60 s\n")

    def test_location_usage(self):
        usage = "usage: mynx location [--gps] [--timeout SECONDS] | --stream [--every SECONDS] [--gps]"
        for args in [("--fast",), ("--timeout",), ("--every", "2"), ("--stream", "--timeout", "5"), ("x",)]:
            run = self.mynx("location", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn(usage, run.stderr, args)

    # --- sensor -------------------------------------------------------------

    READING = {"sensor": "accelerometer", "values": {"x": 0.1235, "y": 9.8067, "z": -0.5}, "unit": "m/s²",
               "accuracy": "high", "time": 1791177403145}
    LIGHT = {"sensor": "light", "values": {"illuminance": 108}, "unit": "lx", "accuracy": "medium",
             "time": 1791177403245}

    def test_sensor_list(self):
        sensors = [{"name": "accelerometer", "values": ["x", "y", "z"], "unit": "m/s²"},
                   {"name": "rotation-vector", "values": ["x", "y", "z", "w"], "unit": ""},
                   {"name": "light", "values": ["illuminance"], "unit": "lx"},
                   {"name": "magnetic-field-uncalibrated", "values": ["x", "bias-x"], "unit": "µT"}]
        self.start_app({"sensor-list": {"ok": True, "sensors": sensors}})
        run = self.mynx("sensor", "list")
        self.assertEqual(run.returncode, 0, run.stderr)
        # Values line up under the longest name.
        self.assertEqual(run.stdout, "accelerometer               x y z m/s²\n"
                                     "rotation-vector             x y z w\n"
                                     "light                       illuminance lx\n"
                                     "magnetic-field-uncalibrated x bias-x µT\n")
        self.assertEqual(self.app.requests, [["sensor-list"]])
        self.assertEqual(json.loads(self.mynx("sensor", "list", "--json").stdout), {"ok": True, "sensors": sensors})

    def test_sensor_prints_one_reading(self):
        self.start_app({"sensor": lambda name, *rest: {"ok": True, "reading": self.READING if name == "accelerometer"
                                                       else self.LIGHT}})
        run = self.mynx("sensor", "accelerometer")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "x=0.1235 y=9.8067 z=-0.5 m/s²\n")
        self.assertEqual(self.mynx("sensor", "light").stdout, "108 lx\n")
        self.assertEqual(json.loads(self.mynx("sensor", "accelerometer", "--json").stdout),
                         {"ok": True, "reading": self.READING})
        self.assertEqual(self.app.requests[0], ["sensor", "accelerometer"])

    def test_sensor_options(self):
        self.start_app({"sensor": {"ok": True, "reading": self.LIGHT},
                        "sensor-stream": {"ok": True, "_lines": []}})
        self.assertEqual(self.mynx("sensor", "light", "--timeout", "30").returncode, 0)
        self.assertEqual(self.mynx("sensor", "--stream", "gyroscope", "--rate", "50").returncode, 0)
        self.assertEqual(self.app.requests, [["sensor", "light", "timeout=30"],
                                             ["sensor-stream", "gyroscope", "rate=50"]])

    def test_sensor_stream_prints_a_line_per_reading(self):
        self.start_app({"sensor-stream": {"ok": True, "_lines": [self.READING, self.LIGHT]}})
        run = self.mynx("sensor", "accelerometer", "--stream", env={"TZ": "UTC"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "05:16:43.145 x=0.1235 y=9.8067 z=-0.5 m/s²\n"
                                     "05:16:43.245 108 lx\n")
        run = self.mynx("sensor", "accelerometer", "--stream", "--json")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()], [self.READING, self.LIGHT])

    def test_sensor_stream_stops_quietly_on_ctrl_c(self):
        self.start_app({"sensor-stream": {"ok": True, "_lines": [self.READING], "_hold": True}})
        environ = {"PATH": os.environ["PATH"], "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1"}
        proc = subprocess.Popen(["python3", MYNX, "sensor", "accelerometer", "--stream"], env=environ, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertIn("m/s²", proc.stdout.readline())
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, err), (0, ""))
        self.assertTrue(self.app.cancelled)

    def test_sensor_says_why_there_is_no_reading(self):
        self.start_app({"sensor": {"ok": False, "error": "the phone has no pressure sensor"}})
        run = self.mynx("sensor", "pressure")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: the phone has no pressure sensor\n")

    def test_sensor_usage(self):
        usage = "usage: mynx sensor list | NAME [--timeout SECONDS] | NAME --stream [--rate HZ]"
        for args in [(), ("--stream",), ("light", "--fast"), ("light", "--timeout"), ("light", "--rate", "5"),
                     ("light", "--stream", "--timeout", "5"), ("light", "dark"), ("list", "x")]:
            run = self.mynx("sensor", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn(usage, run.stderr, args)

    # --- battery ------------------------------------------------------------

    BATTERY = {"percent": 82, "status": "charging", "plugged": "usb", "health": "good", "temperature": 31.5,
               "voltage": 4.123, "current": 1.204, "current_average": 1.15, "charge": 3912, "time_to_full": 4320,
               "cycles": 142, "technology": "Li-ion", "battery_saver": False, "thermal": "none",
               "time": 1791177403145}
    UNKNOWN_BATTERY = {"percent": 40, "status": "discharging", "plugged": None, "health": "unknown",
                       "temperature": None, "voltage": None, "current": -0.45, "current_average": None,
                       "charge": None, "time_to_full": None, "cycles": None, "technology": None,
                       "battery_saver": True, "thermal": "moderate", "time": 1791177463145}

    def test_battery_shows_everything_the_phone_says(self):
        self.start_app({"battery": {"ok": True, "battery": self.BATTERY}})
        run = self.mynx("battery")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Level          82 %\n"
                                     "Status         charging (USB), full in 1 h 12 min\n"
                                     "Temperature    31.5 °C\n"
                                     "Health         good\n"
                                     "Voltage        4.12 V\n"
                                     "Current        1.20 A in (average 1.15 A)\n"
                                     "Charge         3912 mAh\n"
                                     "Cycles         142\n"
                                     "Technology     Li-ion\n"
                                     "Battery saver  off\n"
                                     "Thermal        none\n")
        self.assertEqual(self.app.requests, [["battery"]])
        self.assertEqual(json.loads(self.mynx("battery", "--json").stdout), {"ok": True, "battery": self.BATTERY})

    def test_battery_leaves_out_what_the_phone_doesnt_say(self):
        self.start_app({"battery": {"ok": True, "battery": self.UNKNOWN_BATTERY}})
        run = self.mynx("battery")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Level          40 %\n"
                                     "Status         discharging\n"
                                     "Health         unknown\n"
                                     "Current        0.45 A out\n"
                                     "Battery saver  on\n"
                                     "Thermal        moderate\n")

    def test_battery_time_to_full_under_an_hour(self):
        self.start_app({"battery": {"ok": True, "battery": dict(self.BATTERY, plugged="ac", time_to_full=1500)}})
        self.assertIn("Status         charging (AC), full in 25 min\n", self.mynx("battery").stdout)

    def test_battery_stream_prints_a_line_per_change(self):
        self.start_app({"battery-stream": {"ok": True, "_lines": [self.BATTERY, self.UNKNOWN_BATTERY]}})
        run = self.mynx("battery", "--stream", env={"TZ": "UTC"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "05:16:43 82 % charging (USB) 31.5 °C 1.20 A in\n"
                                     "05:17:43 40 % discharging 0.45 A out, battery saver, thermal moderate\n")
        self.assertEqual(self.app.requests, [["battery-stream"]])
        run = self.mynx("battery", "--stream", "--json")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()],
                         [self.BATTERY, self.UNKNOWN_BATTERY])

    def test_battery_stream_every_few_seconds(self):
        self.start_app({"battery-stream": {"ok": True, "_lines": []}})
        self.assertEqual(self.mynx("battery", "--stream", "--every", "30").returncode, 0)
        self.assertEqual(self.app.requests, [["battery-stream", "interval=30"]])

    def test_battery_stream_stops_quietly_on_ctrl_c(self):
        self.start_app({"battery-stream": {"ok": True, "_lines": [self.BATTERY], "_hold": True}})
        proc = self.popen("battery", "--stream")
        self.assertIn("82 %", proc.stdout.readline())
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, err), (0, ""))
        self.assertTrue(self.app.cancelled)

    def test_battery_usage(self):
        usage = "usage: mynx battery [--stream [--every SECONDS]]"
        for args in [("--every", "5"), ("--stream", "--every"), ("now",), ("--fast",)]:
            run = self.mynx("battery", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn(usage, run.stderr, args)

    # --- camera and torch ---------------------------------------------------

    def test_camera_saves_to_the_files_full_path(self):
        self.start_app({"camera": {"ok": True, "file": "/srv/a.jpg", "bytes": 2_400_000}})
        run = self.mynx("camera", "a.jpg", cwd="/srv")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Saved /srv/a.jpg (2.3 MB)\n")
        self.assertEqual(self.app.requests, [["camera", "/srv/a.jpg"]])
        self.assertEqual(json.loads(self.mynx("camera", "/srv/a.jpg", "--json").stdout),
                         {"ok": True, "file": "/srv/a.jpg", "bytes": 2_400_000})

    def test_camera_quick_from_the_front_or_back(self):
        self.start_app({"camera-quick": {"ok": True, "file": "/srv/a.jpg", "bytes": 900_000}})
        run = self.mynx("camera", "--quick", "front", "/srv/a.jpg")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Saved /srv/a.jpg (879 KB)\n")
        self.assertEqual(self.mynx("camera", "/srv/a.jpg", "--quick", "back").returncode, 0)
        self.assertEqual(self.app.requests, [["camera-quick", "/srv/a.jpg", "front"],
                                             ["camera-quick", "/srv/a.jpg", "back"]])

    def test_camera_says_why_there_is_no_photo(self):
        self.start_app({"camera": {"ok": False, "error": "no photo was taken"}})
        run = self.mynx("camera", "/srv/a.jpg")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: no photo was taken\n")

    def test_camera_stops_quietly_on_ctrl_c(self):
        self.start_app({"camera-quick": {"ok": True, "_lines": [], "_hold": True}})
        environ = {"PATH": os.environ["PATH"], "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1"}
        proc = subprocess.Popen(["python3", MYNX, "camera", "--quick", "back", "/srv/a.jpg"], env=environ,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        while not self.app.requests:
            time.sleep(0.01)
        time.sleep(0.2)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, out, err), (130, "", ""))
        self.assertTrue(self.app.cancelled)

    def test_camera_usage(self):
        usage = "usage: mynx camera FILE [--quick front|back]"
        for args in [(), ("a.jpg", "b.jpg"), ("a.jpg", "--quick"), ("a.jpg", "--fast"), ("--quick", "back")]:
            run = self.mynx("camera", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn(usage, run.stderr, args)

    def test_torch_on_at_a_strength_and_off(self):
        self.start_app({"torch": {"ok": True}})
        for args in [("on",), ("on", "40"), ("off",)]:
            run = self.mynx("torch", *args)
            self.assertEqual((run.returncode, run.stdout), (0, ""), run.stderr)
        self.assertEqual(self.app.requests, [["torch", "on"], ["torch", "on", "40"], ["torch", "off"]])

    def test_torch_usage(self):
        for args in [(), ("bright",), ("off", "5"), ("on", "5", "6")]:
            run = self.mynx("torch", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx torch on [PERCENT] | off", run.stderr, args)

    # --- storage ------------------------------------------------------------

    def test_storage_says_whether_debian_sees_all_of_the_phones_storage(self):
        self.start_app({"storage": {"ok": True, "access": "some"}})
        run = self.mynx("storage")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Phone storage: only some files (mynx storage allow asks for all)\n")
        run = self.mynx("--json", "storage", "status")
        self.assertEqual(json.loads(run.stdout), {"ok": True, "access": "some"})
        self.assertEqual(self.app.requests, [["storage"], ["storage", "status"]])

    def test_storage_with_all_files(self):
        self.start_app({"storage": {"ok": True, "access": "all"}})
        self.assertEqual(self.mynx("storage").stdout, "Phone storage: all files\n")
        self.assertEqual(self.mynx("storage", "allow").stdout, "Phone storage: all files\n")

    def test_storage_allow_says_what_to_turn_on_in_androids_settings(self):
        self.start_app({"storage": {"ok": True, "access": "some", "asked": "settings"}})
        run = self.mynx("storage", "allow")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Android's settings are open: turn on \"Allow access to manage all files\", "
                                     "then come back. mynx storage checks.\n")
        self.assertEqual(self.app.requests, [["storage", "allow"]])

    def test_storage_allow_on_older_androids_is_a_dialog(self):
        self.start_app({"storage": {"ok": True, "access": "some", "asked": "dialog"}})
        self.assertEqual(self.mynx("storage", "allow").stdout,
                         "Android asks on the phone's screen: allow it. mynx storage checks.\n")

    def test_storage_usage(self):
        for args in [("grant",), ("allow", "now"), ("status", "x")]:
            run = self.mynx("storage", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx storage [status] | allow", run.stderr, args)

    # --- rotation -----------------------------------------------------------

    def test_rotation_lock_is_held_by_the_program_that_runs_mynx(self):
        self.start_app({"rotation": {"ok": True, "locked": "current"}})
        run = self.mynx("rotation", "lock")
        self.assertEqual((run.returncode, run.stdout), (0, "Rotation: locked as it is\n"), run.stderr)
        self.assertEqual(self.app.requests, [["rotation", "lock", str(os.getpid())]])

    def test_rotation_lock_to_a_side_or_for_another_process(self):
        self.start_app({"rotation": {"ok": True, "locked": "landscape"}})
        run = self.mynx("rotation", "lock", "landscape", "--pid", "77")
        self.assertEqual((run.returncode, run.stdout), (0, "Rotation: locked to landscape\n"), run.stderr)
        self.assertEqual(self.app.requests, [["rotation", "lock", "77", "landscape"]])

    def test_rotation_unlock_and_status(self):
        self.start_app({"rotation": {"ok": True, "locked": "no"}})
        self.assertEqual(self.mynx("rotation", "unlock").stdout, "Rotation: free\n")
        self.assertEqual(self.mynx("rotation").stdout, "Rotation: free\n")
        run = self.mynx("--json", "rotation", "status")
        self.assertEqual(json.loads(run.stdout), {"ok": True, "locked": "no"})
        self.assertEqual(self.app.requests, [["rotation", "unlock"], ["rotation", "status"], ["rotation", "status"]])

    def test_rotation_usage(self):
        for args in [("spin",), ("lock", "sideways"), ("lock", "--pid"), ("lock", "--pid", "x"), ("unlock", "now")]:
            run = self.mynx("rotation", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx rotation [status] | lock [portrait|landscape] [--pid PID] | unlock",
                          run.stderr, args)

    # --- usb ----------------------------------------------------------------

    @staticmethod
    def usb_device(ids="1a86:7523", product="USB Serial", ports=(), allowed=True, error=None, **fields):
        device = {"id": "/dev/bus/usb/001/002", "ids": ids, "manufacturer": None, "product": product,
                  "serial": None, "driver": "ch34x", "allowed": allowed, "error": error,
                  "ports": [{"name": name, "path": f"/dev/serial/{name}", "url": f"rfc2217://localhost:{tcp}",
                             "tcp_port": tcp, "in_use": in_use} for name, tcp, in_use in ports]}
        device.update(fields)
        return device

    def test_usb_says_a_path_waits_while_a_url_has_the_port(self):
        device = self.usb_device(ports=[("ttyUSB0", 2217, True)])
        device["ports"][0]["waiting"] = True
        self.start_app({"usb-list": {"ok": True, "devices": [device]}})
        run = self.mynx("usb")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout,
                         "ttyUSB0  USB Serial (1a86:7523), in use\n"
                         "  /dev/serial/ttyUSB0 (waiting: a program has the URL)\n"
                         "  rfc2217://localhost:2217\n"
                         "A serial monitor: mynx usb monitor [PORT]\n")

    def test_usb_lists_ports_with_their_paths_and_urls(self):
        devices = [
            self.usb_device(ports=[("ttyUSB0", 2217, True)]),
            self.usb_device(ids="10c4:ea70", product="CP2105", ports=[("ttyUSB1", 2218, False), ("ttyUSB2", 2219, False)]),
            self.usb_device(ids="303a:1001", product="USB JTAG/serial debug unit", allowed=False),
            self.usb_device(ids="0403:6001", product=None, error="couldn't open it: busy"),
        ]
        self.start_app({"usb-list": {"ok": True, "devices": devices}})
        for args in [("usb",), ("usb", "list")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout,
                             "ttyUSB0  USB Serial (1a86:7523), in use\n"
                             "  /dev/serial/ttyUSB0\n"
                             "  rfc2217://localhost:2217\n"
                             "ttyUSB1  CP2105 (10c4:ea70)\n"
                             "  /dev/serial/ttyUSB1\n"
                             "  rfc2217://localhost:2218\n"
                             "ttyUSB2  CP2105 (10c4:ea70)\n"
                             "  /dev/serial/ttyUSB2\n"
                             "  rfc2217://localhost:2219\n"
                             "USB JTAG/serial debug unit (303a:1001): not allowed\n"
                             "  mynx usb allow 303a:1001 (app on screen)\n"
                             "USB device (0403:6001): couldn't open it: busy\n"
                             "A serial monitor: mynx usb monitor [PORT]\n")
        self.assertEqual(self.app.requests, [["usb-list"], ["usb-list"]])
        self.assertEqual(json.loads(self.mynx("usb", "--json").stdout), {"ok": True, "devices": devices})

    def test_usb_with_nothing_connected_says_how(self):
        self.start_app({"usb-list": {"ok": True, "devices": []}})
        run = self.mynx("usb")
        self.assertEqual(run.returncode, 0)
        self.assertIn("No USB device", run.stdout)
        self.assertIn("OTG", run.stdout)

    def test_usb_an_allowed_device_without_ports_yet_says_so(self):
        # Seen on the phone: between Android's OK and the app opening it.
        device = self.usb_device(ids="2341:8037", product="Arduino Micro")
        self.start_app({"usb-list": {"ok": True, "devices": [device]}})
        run = self.mynx("usb")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Arduino Micro (2341:8037): no port yet; the app is opening it\n"
                                     "  if it stays so: mynx usb allow 2341:8037\n")

    def test_usb_lists_a_device_with_no_serial_driver_by_its_raw_path(self):
        devices = [
            self.usb_device(id="/dev/bus/usb/001/004", ids="2e8a:0003", product="RP2 Boot", driver=None),
            self.usb_device(id="/dev/bus/usb/001/005", ids="0483:df11", product="DFU in FS Mode", driver=None, allowed=False),
        ]
        self.start_app({"usb-list": {"ok": True, "devices": devices}})
        run = self.mynx("usb")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "RP2 Boot (2e8a:0003): raw USB\n"
                                     "  /dev/bus/usb/001/004\n"
                                     "DFU in FS Mode (0483:df11): not allowed\n"
                                     "  mynx usb allow 0483:df11 (app on screen)\n")

    def test_usb_allow_a_device_with_no_serial_driver_shows_its_raw_path(self):
        device = self.usb_device(id="/dev/bus/usb/001/004", ids="2e8a:0003", product="RP2 Boot", driver=None)
        self.start_app({"usb-allow": {"ok": True, "device": device}})
        run = self.mynx("usb", "allow", "2e8a:0003")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Allowed: RP2 Boot (2e8a:0003)\n"
                                     "raw USB  /dev/bus/usb/001/004\n")

    def test_usb_allow_asks_and_shows_the_ports(self):
        device = self.usb_device(ports=[("ttyUSB0", 2217, False)])
        self.start_app({"usb-allow": {"ok": True, "device": device}})
        run = self.mynx("usb", "allow")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Allowed: USB Serial (1a86:7523)\n"
                                     "ttyUSB0  /dev/serial/ttyUSB0\n"
                                     "         rfc2217://localhost:2217\n")
        self.mynx("usb", "allow", "1a86:7523")
        self.assertEqual(self.app.requests, [["usb-allow"], ["usb-allow", "1a86:7523"]])

    def test_usb_allow_refused(self):
        self.start_app({"usb-allow": {"ok": False, "error": "access to 1a86:7523 was denied"}})
        run = self.mynx("usb", "allow")
        self.assertEqual(run.returncode, 2)
        self.assertIn("access to 1a86:7523 was denied", run.stderr)

    def test_usb_url_and_path_of_the_only_port_or_a_named_one(self):
        one = [self.usb_device(ports=[("ttyUSB0", 2217, False)])]
        self.start_app({"usb-list": {"ok": True, "devices": one}})
        self.assertEqual(self.mynx("usb", "url").stdout, "rfc2217://localhost:2217\n")
        self.assertEqual(self.mynx("usb", "path").stdout, "/dev/serial/ttyUSB0\n")
        self.assertEqual(self.mynx("usb", "url", "ttyUSB0").stdout, "rfc2217://localhost:2217\n")
        run = self.mynx("usb", "url", "ttyACM0")
        self.assertEqual(run.returncode, 2)
        self.assertIn("no port ttyACM0 (mynx usb and mynx bt list them)", run.stderr)
        self.assertEqual(json.loads(self.mynx("usb", "url", "--json").stdout),
                         {"ok": True, "url": "rfc2217://localhost:2217", "path": "/dev/serial/ttyUSB0", "name": "ttyUSB0"})

    def test_usb_url_with_several_ports_or_none(self):
        two = [self.usb_device(ports=[("ttyUSB0", 2217, False), ("ttyACM0", 2218, False)])]
        self.start_app({"usb-list": {"ok": True, "devices": two}})
        run = self.mynx("usb", "url")
        self.assertEqual(run.returncode, 2)
        self.assertIn("2 ports: say which (ttyUSB0, ttyACM0)", run.stderr)
        self.app.replies["usb-list"] = {"ok": True, "devices": []}
        run = self.mynx("usb", "path")
        self.assertEqual(run.returncode, 2)
        self.assertIn("no serial port", run.stderr)

    def monitor_env(self):
        # As in the app, where the tools' bin (keybar) comes first on the PATH.
        return {"MYNX_KEYBAR_FILE": "", "PATH": os.path.dirname(MYNX) + ":" + os.environ["PATH"]}

    def test_usb_monitor_runs_the_serial_monitor_with_its_key_bar(self):
        run = self.mynx("usb", "monitor", "--help", env=self.monitor_env())
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("serial: a serial monitor", run.stdout)
        with open(os.path.join(os.path.dirname(MYNX), "serial")) as f:
            self.assertIn("keybar serial,shell ", f.read())

    def test_usb_monitor_needs_a_terminal(self):
        run = self.mynx("usb", "monitor", "ttyACM0", env=self.monitor_env())
        self.assertEqual(run.returncode, 2)
        self.assertIn("needs a terminal", run.stderr)

    def test_fix_links_copies_files_whose_faked_hard_links_a_move_broke(self):
        pkg = os.path.join(self.home, "pkg")
        os.makedirs(pkg)
        with open(os.path.join(pkg, ".l2s.cc0001.0002"), "w") as f:
            f.write("cc")
        os.symlink("/old/.l2s.cc0001.0002", os.path.join(pkg, ".l2s.cc0001"))
        os.symlink("/old/.l2s.cc0001", os.path.join(pkg, "cc"))
        run = self.mynx("fix-links", pkg)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, f"{pkg}: fixed 1 link\n")
        with open(os.path.join(pkg, "cc")) as f:
            self.assertEqual("cc", f.read())
        self.assertEqual(json.loads(self.mynx("fix-links", pkg, "--json").stdout),
                         {"ok": True, "fixed": {pkg: 0}})

    def test_fix_links_needs_folders(self):
        run = self.mynx("fix-links")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx fix-links DIR", run.stderr)
        run = self.mynx("fix-links", os.path.join(self.home, "nope"))
        self.assertEqual(run.returncode, 2)
        self.assertIn("not a folder", run.stderr)

    def test_usb_usage(self):
        for args in [("usb", "list", "x"), ("usb", "allow", "a", "b"), ("usb", "url", "a", "b"), ("usb", "plug")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx usb", run.stderr, args)

    # --- bt -----------------------------------------------------------------

    SPP = {"name": "mynx-spp", "address": "D4:E9:F4:A2:4A:02", "type": "classic", "port": "rfcomm0"}

    @staticmethod
    def bt_port(name="rfcomm0", address="D4:E9:F4:A2:4A:02", device="mynx-spp", tcp=2218, linked=False,
                in_use=False, waiting=False, error=None):
        return {"name": name, "address": address, "device": device, "path": f"/dev/serial/{name}",
                "url": f"rfc2217://localhost:{tcp}" if tcp else None, "tcp_port": tcp, "linked": linked,
                "in_use": in_use, "waiting": waiting, "error": error}

    def test_bt_lists_paired_devices_and_bound_ports(self):
        devices = [self.SPP,
                   {"name": "HC-05", "address": "98:D3:31:F5:12:34", "type": "dual", "port": None},
                   {"name": None, "address": "C0:FF:EE:00:00:01", "type": "le", "port": None}]
        ports = [self.bt_port(linked=True, in_use=True),
                 self.bt_port(name="rfcomm1", address="00:11:22:33:44:55", device=None, tcp=2219,
                              error="couldn't link: the device didn't answer"),
                 self.bt_port(name="rfcomm2", address="98:D3:31:F5:12:34", device="HC-05", tcp=2220, waiting=True)]
        answer = {"ok": True, "enabled": True, "devices": devices, "ports": ports}
        self.start_app({"bt-list": answer})
        for args in [("bt",), ("bt", "list")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout,
                             "Paired devices:\n"
                             "  mynx-spp (D4:E9:F4:A2:4A:02): rfcomm0\n"
                             "  HC-05 (98:D3:31:F5:12:34)\n"
                             "  C0:FF:EE:00:00:01: Bluetooth LE only (mynx ble)\n"
                             "rfcomm0  mynx-spp, linked, in use\n"
                             "  /dev/serial/rfcomm0\n"
                             "  rfc2217://localhost:2218\n"
                             "rfcomm1  00:11:22:33:44:55: couldn't link: the device didn't answer\n"
                             "  /dev/serial/rfcomm1\n"
                             "  rfc2217://localhost:2219\n"
                             "rfcomm2  HC-05, not linked\n"
                             "  /dev/serial/rfcomm2 (waiting: a program has the URL)\n"
                             "  rfc2217://localhost:2220\n"
                             "A serial monitor: mynx usb monitor [PORT]\n")
        self.assertEqual(self.app.requests, [["bt-list"], ["bt-list"]])
        self.assertEqual(json.loads(self.mynx("bt", "--json").stdout), answer)

    def test_bt_lists_ble_uart_ports_with_the_rfcomm_ones(self):
        ports = [self.bt_port(),
                 self.bt_port(name="nus0", address="1C:DB:D4:C5:CF:36", device="mynx-ble", tcp=2417, linked=True,
                              in_use=True)]
        self.start_app({"bt-list": {"ok": True, "enabled": True, "devices": [self.SPP], "ports": ports}})
        run = self.mynx("bt")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Paired devices:\n"
                                     "  mynx-spp (D4:E9:F4:A2:4A:02): rfcomm0\n"
                                     "rfcomm0  mynx-spp, not linked\n"
                                     "  /dev/serial/rfcomm0\n"
                                     "  rfc2217://localhost:2218\n"
                                     "nus0     mynx-ble (BLE UART), linked, in use\n"
                                     "  /dev/serial/nus0\n"
                                     "  rfc2217://localhost:2417\n"
                                     "A serial monitor: mynx usb monitor [PORT]\n")

    def test_bt_with_paired_devices_and_no_port_says_how_to_bind(self):
        self.start_app({"bt-list": {"ok": True, "enabled": True, "devices": [{**self.SPP, "port": None}],
                                    "ports": []}})
        run = self.mynx("bt")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Paired devices:\n"
                                     "  mynx-spp (D4:E9:F4:A2:4A:02)\n"
                                     "A port for one: mynx bt bind DEVICE\n")

    def test_bt_with_nothing_paired_says_how_to_pair(self):
        self.start_app({"bt-list": {"ok": True, "enabled": True, "devices": [], "ports": []}})
        run = self.mynx("bt")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "No paired device. Pair a device in Android's\n"
                                     "Bluetooth settings: mynx bt settings\n")

    def test_bt_off_says_so_and_shows_the_bound_ports(self):
        self.start_app({"bt-list": {"ok": True, "enabled": False, "devices": [],
                                    "ports": [self.bt_port(tcp=None)]}})
        run = self.mynx("bt")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Bluetooth is off: turn it on in Android.\n"
                                     "rfcomm0  mynx-spp, not linked\n"
                                     "  /dev/serial/rfcomm0\n")

    def test_bt_refused_says_why(self):
        self.start_app({"bt-list": {"ok": False, "error": "android-bluetooth is off (mynx set android-bluetooth on)"}})
        run = self.mynx("bt")
        self.assertEqual(run.returncode, 2)
        self.assertIn("mynx: android-bluetooth is off (mynx set android-bluetooth on)", run.stderr)

    def test_bt_bind_shows_the_port(self):
        port = self.bt_port()
        self.start_app({"bt-bind": {"ok": True, "port": port}})
        run = self.mynx("bt", "bind", "mynx-spp")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "rfcomm0  mynx-spp (D4:E9:F4:A2:4A:02)\n"
                                     "  /dev/serial/rfcomm0\n"
                                     "  rfc2217://localhost:2218\n"
                                     "The link opens when a program opens the port.\n")
        self.mynx("bt", "bind", "D4:E9:F4:A2:4A:02", "rfcomm3")
        self.assertEqual(self.app.requests, [["bt-bind", "mynx-spp"], ["bt-bind", "D4:E9:F4:A2:4A:02", "rfcomm3"]])
        self.assertEqual(json.loads(self.mynx("bt", "bind", "mynx-spp", "--json").stdout),
                         {"ok": True, "port": port})

    def test_bt_bind_waits_as_long_as_the_app_says(self):
        # The first use asks for Android's Bluetooth permission.
        folder = self.requests

        def bind(*args):
            for entry in os.listdir(folder):
                if entry.endswith(".req"):
                    with open(os.path.join(folder, entry[:-4] + ".wait"), "w") as f:
                        f.write("120")
            time.sleep(1.5)  # longer than MYNX_TIMEOUT
            return {"ok": True, "port": self.bt_port(tcp=None)}

        self.start_app({"bt-bind": bind})
        run = self.mynx("bt", "bind", "mynx-spp")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "rfcomm0  mynx-spp (D4:E9:F4:A2:4A:02)\n"
                                     "  /dev/serial/rfcomm0\n"
                                     "The link opens when a program opens the port.\n")

    def test_bt_bind_refused(self):
        self.start_app({"bt-bind": {"ok": False, "error": "Bluetooth isn't allowed: mynx bt bind again"}})
        run = self.mynx("bt", "bind", "mynx-spp")
        self.assertEqual(run.returncode, 2)
        self.assertIn("mynx: Bluetooth isn't allowed", run.stderr)

    def test_bt_unbind_and_settings(self):
        self.start_app({"bt-unbind": {"ok": True, "removed": ["rfcomm0", "rfcomm1"]}, "bt-settings": {"ok": True}})
        run = self.mynx("bt", "unbind", "mynx-spp")
        self.assertEqual((run.returncode, run.stdout), (0, "Removed rfcomm0, rfcomm1\n"), run.stderr)
        self.assertEqual(json.loads(self.mynx("bt", "unbind", "rfcomm0", "--json").stdout),
                         {"ok": True, "removed": ["rfcomm0", "rfcomm1"]})
        run = self.mynx("bt", "settings")
        self.assertEqual((run.returncode, run.stdout), (0, ""), run.stderr)
        self.assertEqual(self.app.requests, [["bt-unbind", "mynx-spp"], ["bt-unbind", "rfcomm0"], ["bt-settings"]])

    def test_bt_usage(self):
        for args in [("bt", "list", "x"), ("bt", "bind"), ("bt", "bind", "a", "b", "c"), ("bt", "unbind"),
                     ("bt", "settings", "x"), ("bt", "pair")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx bt", run.stderr, args)

    # --- ble -----------------------------------------------------------------

    C3 = {"address": "D4:E9:F4:A2:4A:06", "address_type": "public", "name": "mynx-c3", "rssi": -48,
          "services": ["0000180f-0000-1000-8000-00805f9b34fb", "6e400001-b5a3-f393-e0a9-e50e24dcca9e"],
          "manufacturer": [{"company": 741, "hex": "0a 1b"}], "connectable": True, "time": 1791177403145}
    TAG = {"address": "C0:FF:EE:00:00:01", "address_type": "random", "name": None, "rssi": -80, "services": [],
           "manufacturer": [{"company": 76, "hex": "02 15 fd a5 06 93 a4 e2 4f b1 af cf c6 eb 07 64 78 25 27 11 "
                                                   "4b c8 00 01 c5"}],
           "connectable": False, "time": 1791177403245}
    C3_DEV = {"address": "D4:E9:F4:A2:4A:06", "name": "mynx-c3"}
    NUS = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
    NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
    NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
    LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"
    CCCD = "00002902-0000-1000-8000-00805f9b34fb"

    def test_ble_scan_lists_the_devices(self):
        answer = {"ok": True, "devices": [self.C3, self.TAG]}
        self.start_app({"ble-scan": answer})
        run = self.mynx("ble", "scan")
        self.assertEqual(run.returncode, 0, run.stderr)
        # 16-bit UUIDs short where the SIG's base applies; long data wraps.
        self.assertEqual(run.stdout, "D4:E9:F4:A2:4A:06   -48 dBm  mynx-c3\n"
                                     "  services 180f, 6e400001-b5a3-f393-e0a9-e50e24dcca9e\n"
                                     "  maker 0x02e5: 0a 1b\n"
                                     "C0:FF:EE:00:00:01   -80 dBm  (no name), not connectable\n"
                                     "  maker 0x004c: 02 15 fd a5 06 93 a4 e2 4f b1 af cf c6\n"
                                     "    eb 07 64 78 25 27 11 4b c8 00 01 c5\n")
        self.assertTrue(all(len(line) <= 56 for line in run.stdout.splitlines()))
        self.assertEqual(json.loads(self.mynx("ble", "scan", "--json").stdout), answer)
        self.assertEqual(self.app.requests, [["ble-scan"], ["ble-scan"]])

    def test_ble_scan_options(self):
        self.start_app({"ble-scan": {"ok": True, "devices": []}, "ble-scan-stream": {"ok": True, "_lines": []}})
        run = self.mynx("ble", "scan", "--seconds", "10", "--name", "c3", "--service", "180f", "--all")
        self.assertEqual(run.returncode, 0, run.stderr)
        run = self.mynx("ble", "scan", "--stream", "--name", "mynx c3", "--all")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.app.requests, [["ble-scan", "seconds=10", "name=c3", "service=180f", "all"],
                                             ["ble-scan-stream", "name=mynx c3", "all"]])

    def test_ble_scan_with_nothing_found_says_what_to_try(self):
        self.start_app({"ble-scan": {"ok": True, "devices": []}})
        run = self.mynx("ble", "scan")
        self.assertEqual((run.returncode, run.stdout),
                         (0, "No device found. Devices with no name and no\n"
                             "services too: mynx ble scan --all\n"), run.stderr)
        run = self.mynx("ble", "scan", "--all")
        self.assertEqual(run.stdout, "No device found.\n")

    def test_ble_scan_stream_prints_a_line_per_advertisement(self):
        self.start_app({"ble-scan-stream": {"ok": True, "_lines": [self.C3, self.TAG]}})
        run = self.mynx("ble", "scan", "--stream", env={"TZ": "UTC"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "05:16:43.145 D4:E9:F4:A2:4A:06   -48 dBm  mynx-c3\n"
                                     "05:16:43.245 C0:FF:EE:00:00:01   -80 dBm  (no name)\n")
        run = self.mynx("ble", "scan", "--stream", "--json")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()], [self.C3, self.TAG])

    def test_ble_scan_stream_stops_quietly_on_ctrl_c(self):
        self.start_app({"ble-scan-stream": {"ok": True, "_lines": [self.C3], "_hold": True}})
        proc = self.popen("ble", "scan", "--stream")
        self.assertIn("mynx-c3", proc.stdout.readline())
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, err), (0, ""))
        self.assertTrue(self.app.cancelled)

    def test_ble_scan_refused_says_why(self):
        self.start_app({"ble-scan": {"ok": False, "error": "6 scans within 30 s: Android would find nothing; "
                                                           "wait 12 s"}})
        run = self.mynx("ble", "scan")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: 6 scans within 30 s: Android would find nothing; wait 12 s\n")

    def test_ble_services_shows_the_table_as_a_tree(self):
        answer = {"ok": True, "device": self.C3_DEV, "mtu": 247, "services": [
            {"uuid": "0000180f-0000-1000-8000-00805f9b34fb", "name": "battery", "characteristics": [
                {"uuid": self.LEVEL, "name": "battery-level", "properties": ["read", "notify"],
                 "descriptors": [self.CCCD]}]},
            {"uuid": self.NUS, "name": "nordic-uart", "characteristics": [
                {"uuid": self.NUS_RX, "name": "nus-rx", "properties": ["write", "write-no-response"],
                 "descriptors": []},
                {"uuid": self.NUS_TX, "name": "nus-tx", "properties": ["notify"], "descriptors": [self.CCCD]}]},
            {"uuid": "12345678-1234-5678-1234-56789abcdef0", "name": None, "characteristics": [
                {"uuid": "12345678-1234-5678-1234-56789abcdef1", "name": None, "properties": ["read", "write"],
                 "descriptors": []}]}]}
        self.start_app({"ble-services": answer})
        run = self.mynx("ble", "services", "mynx-c3")
        self.assertEqual(run.returncode, 0, run.stderr)
        # Properties go on a line of their own when they don't fit.
        self.assertEqual(run.stdout, "mynx-c3 (D4:E9:F4:A2:4A:06), MTU 247\n"
                                     "180f battery\n"
                                     "  2a19 battery-level: read, notify\n"
                                     "6e400001-b5a3-f393-e0a9-e50e24dcca9e nordic-uart\n"
                                     "  6e400002-b5a3-f393-e0a9-e50e24dcca9e nus-rx\n"
                                     "    write, write-no-response\n"
                                     "  6e400003-b5a3-f393-e0a9-e50e24dcca9e nus-tx: notify\n"
                                     "12345678-1234-5678-1234-56789abcdef0\n"
                                     "  12345678-1234-5678-1234-56789abcdef1: read, write\n")
        self.assertEqual(json.loads(self.mynx("ble", "services", "D4:E9:F4:A2:4A:06", "--json").stdout), answer)
        self.assertEqual(self.app.requests, [["ble-services", "mynx-c3"], ["ble-services", "D4:E9:F4:A2:4A:06"]])

    def test_ble_read_prints_the_value(self):
        def read(device, char, *options):
            if options == ("as=hex",) or char == "nus-tx":
                return {"ok": True, "device": self.C3_DEV, "char": self.NUS_TX, "name": "nus-tx", "as": "hex",
                        "value": "0a 1b", "hex": "0a 1b"}
            if options == ("as=text",):
                return {"ok": True, "device": self.C3_DEV, "char": self.LEVEL, "name": "battery-level",
                        "as": "text", "value": "W", "hex": "57"}
            return {"ok": True, "device": self.C3_DEV, "char": self.LEVEL, "name": "battery-level", "as": "u8",
                    "value": 87, "hex": "57"}

        self.start_app({"ble-read": read})
        run = self.mynx("ble", "read", "mynx-c3", "battery-level")
        self.assertEqual((run.returncode, run.stdout), (0, "87 (hex 57)\n"), run.stderr)
        self.assertEqual(self.mynx("ble", "read", "mynx-c3", "nus-tx").stdout, "0a 1b\n")
        self.assertEqual(self.mynx("ble", "read", "mynx-c3", "2a19", "--as", "hex").stdout, "0a 1b\n")
        self.assertEqual(self.mynx("ble", "read", "mynx-c3", "2a19", "--as", "text").stdout, "W (hex 57)\n")
        self.assertEqual(json.loads(self.mynx("ble", "read", "mynx-c3", "battery-level", "--json").stdout),
                         read("mynx-c3", "battery-level"))
        self.assertEqual(self.app.requests, [["ble-read", "mynx-c3", "battery-level"],
                                             ["ble-read", "mynx-c3", "nus-tx"],
                                             ["ble-read", "mynx-c3", "2a19", "as=hex"],
                                             ["ble-read", "mynx-c3", "2a19", "as=text"],
                                             ["ble-read", "mynx-c3", "battery-level"]])

    def test_ble_write_says_how_much_it_wrote(self):
        def write(device, char, value, *options):
            return {"ok": True, "device": self.C3_DEV, "char": self.NUS_RX if char == "nus-rx" else
                    "12345678-1234-5678-1234-56789abcdef1", "name": "nus-rx" if char == "nus-rx" else None,
                    "bytes": 1 if value == "-5" else 6}

        self.start_app({"ble-write": write})
        run = self.mynx("ble", "write", "mynx-c3", "nus-rx", "hello!", "--as", "text", "--no-response")
        self.assertEqual((run.returncode, run.stdout), (0, "Wrote 6 bytes to nus-rx\n"), run.stderr)
        # A negative number is a value, not an option.
        run = self.mynx("ble", "write", "mynx-c3", "12345678-1234-5678-1234-56789abcdef1", "-5", "--as", "i8")
        self.assertEqual((run.returncode, run.stdout),
                         (0, "Wrote 1 byte to 12345678-1234-5678-1234-56789abcdef1\n"), run.stderr)
        self.mynx("ble", "write", "mynx-c3", "nus-rx", "0a 1b")
        self.assertEqual(json.loads(self.mynx("ble", "write", "mynx-c3", "nus-rx", "0a1b", "--json").stdout),
                         write("mynx-c3", "nus-rx", "0a1b"))
        self.assertEqual(self.app.requests, [
            ["ble-write", "mynx-c3", "nus-rx", "hello!", "as=text", "no-response"],
            ["ble-write", "mynx-c3", "12345678-1234-5678-1234-56789abcdef1", "-5", "as=i8"],
            ["ble-write", "mynx-c3", "nus-rx", "0a 1b"],
            ["ble-write", "mynx-c3", "nus-rx", "0a1b"]])

    def test_ble_write_refused_says_why(self):
        self.start_app({"ble-write": {"ok": False, "error": "nus-tx can't be written (notify)"}})
        run = self.mynx("ble", "write", "mynx-c3", "nus-tx", "00")
        self.assertEqual((run.returncode, run.stderr), (2, "mynx: nus-tx can't be written (notify)\n"))

    def notification(self, value, hex_, ms):
        return {"char": self.LEVEL, "name": "battery-level", "as": "u8", "value": value, "hex": hex_,
                "time": 1791177403000 + ms}

    def test_ble_notify_prints_each_value_with_its_time(self):
        lines = [self.notification(87, "57", 145), self.notification(86, "56", 1145)]
        self.start_app({"ble-notify": {"ok": True, "_lines": lines}})
        run = self.mynx("ble", "notify", "mynx-c3", "battery-level", env={"TZ": "UTC"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "05:16:43.145 87 (hex 57)\n"
                                     "05:16:44.145 86 (hex 56)\n")
        run = self.mynx("ble", "notify", "mynx-c3", "2a19", "--as", "hex", "--json")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()], lines)
        self.assertEqual(self.app.requests, [["ble-notify", "mynx-c3", "battery-level"],
                                             ["ble-notify", "mynx-c3", "2a19", "as=hex"]])

    def test_ble_notify_stops_quietly_on_ctrl_c(self):
        self.start_app({"ble-notify": {"ok": True, "_lines": [self.notification(87, "57", 0)], "_hold": True}})
        proc = self.popen("ble", "notify", "mynx-c3", "battery-level")
        self.assertIn("87 (hex 57)", proc.stdout.readline())
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, err), (0, ""))
        self.assertTrue(self.app.cancelled)

    def test_ble_notify_ends_with_the_reason_when_the_link_drops(self):
        self.start_app({"ble-notify": {"ok": False, "error": "link lost",
                                       "_lines": [self.notification(87, "57", 145)]}})
        run = self.mynx("ble", "notify", "mynx-c3", "battery-level", env={"TZ": "UTC"})
        self.assertEqual((run.returncode, run.stdout, run.stderr), (2, "05:16:43.145 87 (hex 57)\n",
                                                                    "mynx: link lost\n"))

    def test_ble_connect_prints_the_link_state(self):
        connected = {"state": "connected", "device": self.C3_DEV, "mtu": 247}
        dropped = {"state": "disconnected", "device": self.C3_DEV, "error": "link lost"}
        self.start_app({"ble-connect": {"ok": False, "error": "link lost", "_lines": [connected, dropped]}})
        run = self.mynx("ble", "connect", "mynx-c3")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stdout, "Connected to mynx-c3 (D4:E9:F4:A2:4A:06), MTU 247\n"
                                     "Other mynx ble commands use this link until Ctrl+C.\n"
                                     "Disconnected\n")
        self.assertEqual(run.stderr, "mynx: link lost\n")
        run = self.mynx("ble", "connect", "mynx-c3", "--json")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()],
                         [connected, dropped, {"ok": False, "error": "link lost"}])
        self.assertEqual(self.app.requests, [["ble-connect", "mynx-c3"], ["ble-connect", "mynx-c3"]])

    def test_ble_connect_lets_go_on_ctrl_c(self):
        connected = {"state": "connected", "device": {"address": "C0:FF:EE:00:00:01", "name": None}, "mtu": 23}
        self.start_app({"ble-connect": {"ok": True, "_lines": [connected], "_hold": True}})
        proc = self.popen("ble", "connect", "C0:FF:EE:00:00:01")
        self.assertEqual(proc.stdout.readline(), "Connected to C0:FF:EE:00:00:01, MTU 23\n")
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, err), (0, ""))
        self.assertTrue(self.app.cancelled)

    def nus_port(self, **kw):
        return self.bt_port(**{"name": "nus0", "address": "1C:DB:D4:C5:CF:36", "device": "mynx-ble",
                               "tcp": 2417, **kw})

    def test_ble_bind_shows_the_port_and_its_kind(self):
        port = self.nus_port()
        self.start_app({"ble-bind": {"ok": True, "port": port, "kind": "nordic-uart"}})
        run = self.mynx("ble", "bind", "mynx-ble")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "nus0     mynx-ble (1C:DB:D4:C5:CF:36), Nordic UART\n"
                                     "  /dev/serial/nus0\n"
                                     "  rfc2217://localhost:2417\n"
                                     "The link opens when a program opens the port.\n")
        self.app.replies["ble-bind"] = {"ok": True, "port": self.nus_port(name="nus3", device=None, tcp=None),
                                        "kind": "hm-10"}
        run = self.mynx("ble", "bind", "1C:DB:D4:C5:CF:36", "nus3")
        self.assertEqual(run.stdout, "nus3     1C:DB:D4:C5:CF:36, HM-10\n"
                                     "  /dev/serial/nus3\n"
                                     "The link opens when a program opens the port.\n")
        self.assertEqual(self.app.requests, [["ble-bind", "mynx-ble"], ["ble-bind", "1C:DB:D4:C5:CF:36", "nus3"]])
        self.app.replies["ble-bind"] = {"ok": True, "port": port, "kind": "nordic-uart"}
        self.assertEqual(json.loads(self.mynx("ble", "bind", "mynx-ble", "--json").stdout),
                         {"ok": True, "port": port, "kind": "nordic-uart"})

    def test_ble_bind_refused_says_why(self):
        self.start_app({"ble-bind": {"ok": False, "error": "mynx-c3 has no Nordic UART or HM-10 service"}})
        run = self.mynx("ble", "bind", "mynx-c3")
        self.assertEqual(run.returncode, 2)
        self.assertIn("mynx: mynx-c3 has no Nordic UART or HM-10 service", run.stderr)

    def test_ble_unbind_says_what_it_removed(self):
        self.start_app({"ble-unbind": {"ok": True, "removed": ["nus0"]}})
        run = self.mynx("ble", "unbind", "mynx-ble")
        self.assertEqual((run.returncode, run.stdout), (0, "Removed nus0\n"), run.stderr)
        self.assertEqual(json.loads(self.mynx("ble", "unbind", "nus0", "--json").stdout),
                         {"ok": True, "removed": ["nus0"]})
        self.assertEqual(self.app.requests, [["ble-unbind", "mynx-ble"], ["ble-unbind", "nus0"]])

    def test_usb_url_path_and_monitor_take_ble_uart_ports(self):
        bt = {"ok": True, "enabled": True, "devices": [], "ports": [self.nus_port()]}
        self.start_app({"usb-list": {"ok": True, "devices": []}, "bt-list": bt})
        self.assertEqual(self.mynx("usb", "url", "nus0").stdout, "rfc2217://localhost:2417\n")
        self.assertEqual(self.mynx("usb", "path", "nus0").stdout, "/dev/serial/nus0\n")
        self.assertEqual(self.mynx("usb", "url").stdout, "rfc2217://localhost:2417\n")

    def test_help_lists_ble_bind(self):
        self.assertIn("bind DEVICE [nusN] | unbind PORT|DEVICE", self.mynx("help").stdout)

    def test_ble_usage(self):
        for args in [(), ("pair",), ("scan", "x"), ("scan", "--seconds"), ("scan", "--stream", "--seconds", "5"),
                     ("scan", "--fast"), ("services",), ("services", "a", "b"), ("read", "a"),
                     ("read", "a", "b", "c"), ("read", "a", "b", "--as"), ("read", "a", "b", "--no-response"),
                     ("write", "a", "b"), ("write", "a", "b", "c", "d"), ("write", "a", "b", "c", "--fast"),
                     ("notify", "a"), ("notify", "a", "b", "--all"), ("connect",), ("connect", "a", "b"),
                     ("bind",), ("bind", "a", "b", "c"), ("bind", "a", "--all"), ("unbind",), ("unbind", "a", "b")]:
            run = self.mynx("ble", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx ble", run.stderr, args)

    def test_help_lists_ble(self):
        self.assertIn("\n  ble        ", self.mynx("help").stdout)

    def test_usb_url_and_path_take_served_bluetooth_ports_too(self):
        usb = [self.usb_device(ports=[("ttyUSB0", 2217, False)])]
        bt = {"ok": True, "enabled": True, "devices": [self.SPP],
              "ports": [self.bt_port(), self.bt_port(name="rfcomm1", tcp=None)]}
        self.start_app({"usb-list": {"ok": True, "devices": usb}, "bt-list": bt})
        self.assertEqual(self.mynx("usb", "url", "rfcomm0").stdout, "rfc2217://localhost:2218\n")
        self.assertEqual(self.mynx("usb", "path", "rfcomm0").stdout, "/dev/serial/rfcomm0\n")
        run = self.mynx("usb", "url")
        self.assertIn("2 ports: say which (ttyUSB0, rfcomm0)", run.stderr)
        self.app.replies["usb-list"] = {"ok": True, "devices": []}
        self.assertEqual(self.mynx("usb", "url").stdout, "rfc2217://localhost:2218\n")
        # A USB command never brings up Bluetooth's permission dialog.
        self.assertIn(["bt-list", "--no-ask"], self.app.requests)
        self.assertNotIn(["bt-list"], self.app.requests)

    def test_usb_url_ignores_bluetooth_when_it_is_refused(self):
        usb = [self.usb_device(ports=[("ttyUSB0", 2217, False)])]
        self.start_app({"usb-list": {"ok": True, "devices": usb},
                        "bt-list": {"ok": False, "error": "android-bluetooth is off (mynx set android-bluetooth on)"}})
        run = self.mynx("usb", "url")
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "rfc2217://localhost:2217\n", ""))
        self.app.replies["usb-list"] = {"ok": True, "devices": []}
        run = self.mynx("usb", "path")
        self.assertEqual(run.returncode, 2)
        self.assertIn("no serial port (mynx usb and mynx bt list them)", run.stderr)

    # --- uf2 ----------------------------------------------------------------

    def test_uf2_usage(self):
        for args in [("uf2", "list", "x"), ("uf2", "flash"), ("uf2", "flash", "a", "b", "c"), ("uf2", "burn")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx uf2", run.stderr, args)

    def test_uf2_flash_checks_the_file_before_looking_for_a_drive(self):
        run = self.mynx("uf2", "flash", os.path.join(self.home, "nope.uf2"))
        self.assertEqual(run.returncode, 2)
        self.assertIn("nope.uf2: No such file", run.stderr)
        notes = os.path.join(self.home, "notes.txt")
        with open(notes, "w") as f:
            f.write("hello\n")
        run = self.mynx("uf2", "flash", notes, "--json")
        self.assertEqual(json.loads(run.stdout), {"ok": False, "error": f"{notes}: not a UF2 file"})

    # --- service ------------------------------------------------------------

    @staticmethod
    def service(name, **fields):
        base = {"name": name, "saved": True, "command": "true", "cwd": "~", "autostart": False,
                "restart": "on-failure", "state": "stopped", "pid": None, "started": None,
                "exit_code": None, "restarts": 0, "open": False}
        base.update(fields)
        return base

    def test_service_list_is_a_table_that_fits_the_phone(self):
        now = int(time.time() * 1000)
        services = [
            self.service("web", state="running", pid=4242, started=now - 3725_000, restarts=2),
            self.service("db", state="stopped", exit_code=0),
            self.service("worker", state="failed", exit_code=1, restarts=5),
            self.service("tab-server", saved=False, state="running", started=now - 150_000),
            self.service("api", state="stopping", started=now - 3 * 86400_000 - 7200_000),
        ]
        self.start_app({"service-list": {"ok": True, "services": services}})
        for args in [("service",), ("service", "list")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 0, run.stderr)
            lines = run.stdout.splitlines()
            self.assertEqual(lines[0].split(), ["NAME", "STATE", "UP", "RESTARTS"])
            self.assertEqual(lines[1].split(), ["web", "running", "1h", "02m", "2"])
            self.assertEqual(lines[2].split(), ["db", "stopped", "(0)", "-", "0"])
            self.assertEqual(lines[3].split(), ["worker", "failed", "(1)", "-", "5"])
            self.assertEqual(lines[4].split(), ["tab-server*", "running", "2m", "0"])
            self.assertEqual(lines[5].split(), ["api", "stopping", "3d", "2h", "0"])
            self.assertIn("* unsaved", lines[-1])
            self.assertIn("mynx service save", lines[-1])
            self.assertTrue(all(len(line) <= 56 for line in lines), lines)
        self.assertEqual(self.app.requests, [["service-list"], ["service-list"]])

    def test_service_list_of_one_never_run(self):
        self.start_app({"service-list": {"ok": True, "services": [self.service("web")]}})
        run = self.mynx("service")
        self.assertEqual(run.stdout.splitlines()[1].split(), ["web", "stopped", "-", "0"])
        self.assertNotIn("unsaved", run.stdout)

    def test_service_list_with_none_says_how_to_add_one(self):
        self.start_app({"service-list": {"ok": True, "services": []}})
        run = self.mynx("service", "list")
        self.assertEqual(run.returncode, 0)
        self.assertIn("No services yet", run.stdout)
        self.assertIn("mynx service add web -- python3 -m http.server 8080", run.stdout)

    def test_service_list_json(self):
        answer = {"ok": True, "services": [self.service("web")]}
        self.start_app({"service-list": answer})
        self.assertEqual(json.loads(self.mynx("service", "--json").stdout), answer)

    def test_service_start_stop_restart_open_remove(self):
        self.start_app({name: {"ok": True} for name in
                        ("service-start", "service-stop", "service-restart", "service-open", "service-remove")})
        for verb, text in [("start", "web: started"), ("stop", "web: stopped"), ("restart", "web: restarted"),
                           ("open", ""), ("remove", "web: removed from ~/.config/mynx/services.conf")]:
            run = self.mynx("service", verb, "web")
            self.assertEqual((run.returncode, run.stdout.strip()), (0, text), run.stderr)
        self.assertEqual(self.app.requests, [["service-start", "web"], ["service-stop", "web"],
                                             ["service-restart", "web"], ["service-open", "web"],
                                             ["service-remove", "web"]])

    def test_service_errors_come_from_the_app(self):
        self.start_app({"service-start": {"ok": False, "error": "no service named web"}})
        run = self.mynx("service", "start", "web")
        self.assertEqual(run.returncode, 2)
        self.assertIn("mynx: no service named web", run.stderr)
        run = self.mynx("service", "start", "web", "--json")
        self.assertEqual(json.loads(run.stdout), {"ok": False, "error": "no service named web"})

    def test_service_stop_waits_as_long_as_the_app_says(self):
        folder = self.requests

        def stop(name):
            for entry in os.listdir(folder):
                if entry.endswith(".req"):
                    with open(os.path.join(folder, entry[:-4] + ".wait"), "w") as f:
                        f.write("10")
            time.sleep(1.5)  # longer than MYNX_TIMEOUT
            return {"ok": True}

        self.start_app({"service-stop": stop})
        run = self.mynx("service", "stop", "web")
        self.assertEqual((run.returncode, run.stdout), (0, "web: stopped\n"), run.stderr)

    def test_service_log(self):
        self.start_app({"service-log": {"ok": True, "log": "Serving HTTP on 0.0.0.0 port 8080\nGET /"}})
        run = self.mynx("service", "log", "web")
        self.assertEqual((run.returncode, run.stdout), (0, "Serving HTTP on 0.0.0.0 port 8080\nGET /\n"))
        run = self.mynx("service", "log", "web", "-n", "20")
        self.assertEqual(run.returncode, 0)
        self.assertEqual(self.app.requests, [["service-log", "web"], ["service-log", "web", "20"]])
        run = self.mynx("service", "log", "web", "--json")
        self.assertEqual(json.loads(run.stdout)["log"], "Serving HTTP on 0.0.0.0 port 8080\nGET /")

    # --- app ----------------------------------------------------------------

    APPS = [
        {"name": "hello", "label": "Hello & Welcome", "path": "/root/apps/hello", "kind": "static",
         "origin": "https://hello.mynx.invalid", "url": "https://hello.mynx.invalid/", "service": None,
         "icon": None, "problems": []},
        {"name": "served", "label": "Served", "path": "/root/apps/served", "kind": "served",
         "origin": "http://127.0.0.1:8765", "url": "http://127.0.0.1:8765/", "service": "served-backend",
         "icon": None, "problems": ["line 4: unknown key 'colour'"]},
    ]

    def test_help_lists_app(self):
        help = self.mynx("help").stdout
        self.assertIn("\n  app          app [list] | open|reload|shortcut NAME | log NAME [-n N]", help)
        self.assertIn("permissions [NAME [PERMISSION allow|deny|ask] | NAME reset]", help)

    PERMISSIONS = [
        {"name": "gadgets", "label": "Gadgets", "installed": True,
         "permissions": {"location": "allow", "camera": "deny", "microphone": "ask", "clipboard": "ask",
                         "notifications": "ask", "bluetooth": "ask", "serial": "ask"}},
        {"name": "old", "label": None, "installed": False,
         "permissions": {"location": "deny", "camera": "ask", "microphone": "ask", "clipboard": "ask",
                         "notifications": "ask", "bluetooth": "ask", "serial": "allow"}},
    ]

    def test_app_permissions_lists_each_apps_answers(self):
        self.start_app({"app-permissions": {"ok": True, "apps": self.PERMISSIONS}})
        run = self.mynx("app", "permissions")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), [
            "gadgets (Gadgets)",
            "  location       allow",
            "  camera         deny",
            "  microphone     ask",
            "  clipboard      ask",
            "  notifications  ask",
            "  bluetooth      ask",
            "  serial         ask",
            "old (not installed)",
            "  location       deny",
            "  camera         ask",
            "  microphone     ask",
            "  clipboard      ask",
            "  notifications  ask",
            "  bluetooth      ask",
            "  serial         allow",
            "ask: asked the first time the app uses it",
        ])
        self.assertEqual(self.app.requests, [["app-permissions"]])

    def test_app_permissions_of_one_app_and_json(self):
        answer = {"ok": True, "apps": self.PERMISSIONS[:1]}
        self.start_app({"app-permissions": answer})
        run = self.mynx("app", "permissions", "gadgets", "--json")
        self.assertEqual(json.loads(run.stdout), answer)
        self.assertEqual(self.app.requests, [["app-permissions", "gadgets"]])

    def test_app_permissions_with_no_apps(self):
        self.start_app({"app-permissions": {"ok": True, "apps": []}})
        run = self.mynx("app", "permissions")
        self.assertEqual(run.returncode, 0)
        self.assertIn("No apps yet", run.stdout)

    def test_app_permissions_refused_is_shown(self):
        error = "no app named nope (mynx app list shows them)"
        self.start_app({"app-permissions": {"ok": False, "error": error}})
        run = self.mynx("app", "permissions", "nope")
        self.assertEqual((run.returncode, run.stderr), (2, f"mynx: {error}\n"))

    def test_app_permission_set(self):
        def reply(name, permission, value):
            return {"ok": True, "name": name, "permission": permission, "value": value}

        self.start_app({"app-permission-set": reply})
        for value, text in [("allow", "gadgets may use location"),
                            ("deny", "gadgets may not use location"),
                            ("ask", "gadgets: location is asked the next time")]:
            run = self.mynx("app", "permissions", "gadgets", "location", value)
            self.assertEqual((run.returncode, run.stdout), (0, text + "\n"), run.stderr)
        run = self.mynx("app", "permissions", "gadgets", "camera", "deny", "--json")
        self.assertEqual(json.loads(run.stdout),
                         {"ok": True, "name": "gadgets", "permission": "camera", "value": "deny"})
        self.assertEqual(self.app.requests[0], ["app-permission-set", "gadgets", "location", "allow"])
        self.assertEqual(self.app.requests[-1], ["app-permission-set", "gadgets", "camera", "deny"])

    def test_app_permission_set_refused_is_shown(self):
        error = "unknown permission 'gps' (location, camera, microphone, clipboard, notifications, bluetooth, serial)"
        self.start_app({"app-permission-set": {"ok": False, "error": error}})
        run = self.mynx("app", "permissions", "gadgets", "gps", "allow")
        self.assertEqual((run.returncode, run.stderr), (2, f"mynx: {error}\n"))

    def test_app_permissions_reset(self):
        self.start_app({"app-permission-set": {"ok": True, "name": "gadgets", "reset": True}})
        run = self.mynx("app", "permissions", "gadgets", "reset")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "gadgets: every permission is asked the next time\n")
        self.assertEqual(self.app.requests, [["app-permission-set", "gadgets", "reset"]])

    def test_app_shortcut(self):
        self.start_app({"app-shortcut": {"ok": True, "name": "gadgets", "id": "app-gadgets"}})
        run = self.mynx("app", "shortcut", "gadgets")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Android asks", run.stdout)
        self.assertIn("home screen", run.stdout)
        run = self.mynx("app", "shortcut", "gadgets", "--json")
        self.assertEqual(json.loads(run.stdout), {"ok": True, "name": "gadgets", "id": "app-gadgets"})
        self.assertEqual(self.app.requests, [["app-shortcut", "gadgets"]] * 2)

    def test_app_shortcut_refused(self):
        error = "mynx must be on screen to add a shortcut"
        self.start_app({"app-shortcut": {"ok": False, "error": error}})
        run = self.mynx("app", "shortcut", "gadgets")
        self.assertEqual((run.returncode, run.stderr), (2, f"mynx: {error}\n"))

    def test_app_permissions_and_shortcut_usage(self):
        for args in [("app", "shortcut"), ("app", "shortcut", "a", "b"), ("app", "permissions", "a", "b"),
                     ("app", "permissions", "a", "location", "allow", "x")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx app", run.stderr, args)
            self.assertIn("permissions", run.stderr, args)

    def test_app_list_is_a_table_with_each_apps_problems(self):
        self.start_app({"app-list": {"ok": True, "apps": self.APPS}})
        for args in [("app",), ("app", "list")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout.splitlines(), [
                "NAME             LABEL                KIND",
                "hello            Hello & Welcome      static",
                "served           Served               served",
                "  line 4: unknown key 'colour'",
            ])
            self.assertTrue(all(len(line) <= 56 for line in run.stdout.splitlines()))
        self.assertEqual(self.app.requests, [["app-list"], ["app-list"]])

    def test_app_list_json_passes_the_answer_through(self):
        answer = {"ok": True, "apps": self.APPS}
        self.start_app({"app-list": answer})
        run = self.mynx("app", "--json")
        self.assertEqual(json.loads(run.stdout), answer)

    def test_app_list_with_no_apps_says_how_to_make_one(self):
        self.start_app({"app-list": {"ok": True, "apps": []}})
        run = self.mynx("app", "list")
        self.assertEqual(run.returncode, 0)
        self.assertIn("No apps yet", run.stdout)
        self.assertIn("~/apps", run.stdout)
        self.assertIn("index.html", run.stdout)

    def test_app_open(self):
        self.start_app({"app-open": {"ok": True, "name": "hello", "opened": True,
                                     "origin": "https://hello.mynx.invalid",
                                     "url": "https://hello.mynx.invalid/", "started_service": False}})
        run = self.mynx("app", "open", "hello")
        self.assertEqual((run.returncode, run.stdout), (0, "Opened hello\n"), run.stderr)
        self.assertEqual(self.app.requests, [["app-open", "hello"]])

    def test_app_open_says_when_it_started_the_service(self):
        self.start_app({"app-open": {"ok": True, "name": "served", "opened": True,
                                     "origin": "http://127.0.0.1:8765",
                                     "url": "http://127.0.0.1:8765/", "started_service": True}})
        run = self.mynx("app", "open", "served")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Opened served", run.stdout)
        self.assertIn("started its service", run.stdout)
        self.assertIn("closing the app stops it", run.stdout)

    def test_app_open_refused(self):
        error = "mynx must be on screen to open an app: bring it to the front and try again"
        self.start_app({"app-open": {"ok": False, "error": error}})
        run = self.mynx("app", "open", "hello")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, f"mynx: {error}\n")

    def test_app_reload(self):
        self.start_app({"app-reload": {"ok": True, "name": "hello"}})
        run = self.mynx("app", "reload", "hello")
        self.assertEqual((run.returncode, run.stdout), (0, "Reloaded hello\n"), run.stderr)
        self.assertEqual(self.app.requests, [["app-reload", "hello"]])

    def test_app_usage(self):
        for args in [("app", "open"), ("app", "reload", "a", "b"), ("app", "frob"), ("app", "list", "x"),
                     ("app", "log"), ("app", "log", "hello", "-n"), ("app", "log", "hello", "-n", "x")]:
            run = self.mynx(*args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx app", run.stderr, args)

    def write_app_log(self, name, lines):
        folder = os.path.join(self.tmp.name, "apps")  # beside the requests folder, as /tmp/.mynx/apps
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name + ".log"), "w") as f:
            f.writelines(line + "\n" for line in lines)

    def test_app_log_reads_the_file_itself(self):
        lines = ["--- opened 2026-11-08 10:00:00 https://hello.mynx.invalid/"]
        lines += [f"[10:00:{i % 60:02d}.000] log /app.js:{i} line {i}" for i in range(150)]
        self.write_app_log("hello", lines)
        run = self.mynx("app", "log", "hello")  # no app answering: it doesn't ask
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), lines[-100:])
        run = self.mynx("app", "log", "hello", "-n", "2")
        self.assertEqual(run.stdout.splitlines(), lines[-2:])
        run = self.mynx("app", "log", "hello", "-n", "1000")
        self.assertEqual(run.stdout.splitlines(), lines)

    def test_app_log_json(self):
        self.write_app_log("hello", ["a", "b", "c"])
        run = self.mynx("app", "log", "hello", "-n", "2", "--json")
        self.assertEqual(json.loads(run.stdout), {"ok": True, "name": "hello", "log": "b\nc\n"})

    def test_app_log_with_no_log_yet(self):
        run = self.mynx("app", "log", "hello")
        self.assertEqual(run.returncode, 2)
        self.assertIn("no log for hello yet", run.stderr)
        self.assertIn("mynx app open hello", run.stderr)

    def test_app_log_refuses_a_name_that_isnt_an_apps(self):
        self.write_app_log("x", ["secret"])
        for name in ["../apps/x", "Bad_Name", "-x"]:
            run = self.mynx("app", "log", name)
            self.assertEqual(run.returncode, 2, name)
            self.assertNotIn("secret", run.stdout)

    def test_app_log_outside_the_app_uses_tmp_mynx(self):
        env = {"MYNX_REQUESTS": ""}
        run = self.mynx("app", "log", "no-such-app-here", env=env)
        self.assertEqual(run.returncode, 2)
        self.assertIn("/tmp/.mynx/apps/no-such-app-here.log", run.stderr)

    def test_service_add_sends_the_command_and_options(self):
        self.start_app({"service-add": {"ok": True}})
        run = self.mynx("service", "add", "web", "--autostart", "--restart", "always", "--cwd", "~/site",
                        "--restart-limit", "3", "--restart-delay", "2", "--stop-timeout", "20",
                        "--", "python3", "-m", "http.server", "8080")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Added web to ~/.config/mynx/services.conf", run.stdout)
        self.assertIn("mynx service start web", run.stdout)
        self.assertEqual(self.app.requests, [[
            "service-add", "web", "command=python3 -m http.server 8080", "cwd=~/site", "autostart=yes",
            "restart=always", "restart-limit=3", "restart-delay=2", "stop-timeout=20"]])

    def test_service_add_keeps_one_argument_as_shell_text_and_quotes_several(self):
        self.start_app({"service-add": {"ok": True}})
        self.mynx("service", "add", "a", "--", "cd site && make serve")
        self.mynx("service", "add", "b", "echo", "two  spaces", "it's")
        self.assertEqual([r[2] for r in self.app.requests],
                         ["command=cd site && make serve", "command=echo 'two  spaces' 'it'\"'\"'s'"])

    def test_service_add_makes_a_relative_folder_absolute(self):
        self.start_app({"service-add": {"ok": True}})
        site = os.path.join(self.tmp.name, "site")
        os.mkdir(site)
        self.mynx("service", "add", "web", "--cwd", "site", "--", "true", cwd=self.tmp.name)
        self.assertEqual(self.app.requests[0][2:], ["command=true", f"cwd={site}"])

    def test_service_adopt_sends_this_tab(self):
        self.start_app({"service-adopt": {"ok": True}})
        run = self.mynx("service", "adopt", "web", env={"MYNX_SHELL": "3"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("This tab is now the service web", run.stdout)
        self.assertIn("mynx service save web", run.stdout)
        self.assertEqual(self.app.requests, [["service-adopt", "web", "3"]])

    def test_service_adopt_outside_a_tab_fails(self):
        self.start_app({})
        run = self.mynx("service", "adopt", "web")
        self.assertEqual(run.returncode, 2)
        self.assertIn("only works in one of the app's tabs", run.stderr)
        self.assertEqual(self.app.requests, [])

    def test_service_save(self):
        self.start_app({"service-save": {"ok": True}})
        run = self.mynx("service", "save", "web")
        self.assertEqual((run.returncode, run.stdout), (0, "Saved web to ~/.config/mynx/services.conf\n"))
        self.mynx("service", "save", "web", "--command", "python3 -m http.server 9000")
        self.assertEqual(self.app.requests, [["service-save", "web"],
                                             ["service-save", "web", "command=python3 -m http.server 9000"]])

    def test_service_autostart_on_and_off(self):
        self.start_app({"service-set": {"ok": True}})
        run = self.mynx("service", "autostart", "web", "on")
        self.assertEqual((run.returncode, run.stdout), (0, "web: autostart on (it starts when the app starts)\n"))
        run = self.mynx("service", "autostart", "web", "off")
        self.assertEqual((run.returncode, run.stdout), (0, "web: autostart off\n"))
        self.assertEqual(self.app.requests, [["service-set", "web", "autostart=yes"],
                                             ["service-set", "web", "autostart=no"]])

    def test_service_usage(self):
        self.start_app({})
        for args in [("frob",), ("start",), ("start", "a", "b"), ("log", "web", "-n"), ("log", "web", "-n", "x"),
                     ("add", "web"), ("add", "web", "--"), ("add", "--", "true"), ("add", "web", "--restart"),
                     ("add", "web", "--bogus", "--", "true"), ("adopt",), ("save", "web", "--command"),
                     ("remove", "a", "b"), ("list", "x"), ("autostart", "web"),
                     ("autostart", "web", "yes"), ("autostart", "on")]:
            run = self.mynx("service", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx service", run.stderr, args)
        self.assertEqual(self.app.requests, [])

    # --- sound --------------------------------------------------------------

    SETTINGS_ON = {"ok": True, "problems": [], "settings": [
        {"key": "sound-device", "value": "on", "default": "on", "choices": ["on", "off"], "description": ""}]}

    def sound(self, *args, stdin="", commands=None, settings=None, restart=0):
        """`mynx sound` with only fake commands on the PATH (this machine
        may have the real PulseAudio), and the server's socket in the test's
        folder. `restart`: seconds after sound-start until sound-server
        writes its new pid (None: never)."""
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir, exist_ok=True)
        os.symlink(shutil.which("bash"), os.path.join(bin_dir, "bash"))
        for name, body in (commands or {}).items():
            self.write(os.path.join(bin_dir, name), "#!" + shutil.which("sh") + "\n" + body + "\n", 0o755)
        self.socket_path = os.path.join(self.tmp.name, "native")
        def start():
            if restart is not None:
                timer = threading.Timer(restart, lambda: self.write(os.path.join(self.tmp.name, "pid"), "222\n"))
                timer.start()
                self.addCleanup(timer.cancel)
            return {"ok": True}
        self.start_app({"settings": settings or self.SETTINGS_ON, "sound-start": start})
        environ = {"PATH": bin_dir, "MYNX_REQUESTS": self.requests, "HOME": self.home,
                   "MYNX_TOOLS": self.tools, "MYNX_TIMEOUT": "1", "PULSE_SERVER": "unix:" + self.socket_path}
        return subprocess.run([sys.executable, MYNX, "sound", *args], input=stdin, capture_output=True,
                              text=True, env=environ)

    def listen(self):
        server = socket.socket(socket.AF_UNIX)
        server.bind(os.path.join(self.tmp.name, "native"))
        server.listen()
        self.addCleanup(server.close)

    def test_sound_says_the_device_is_on_when_the_server_answers(self):
        self.listen()
        run = self.sound(commands={"pulseaudio": "true"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Sound device: on. Programs play through the phone's speaker.\n")

    def test_sound_status_as_json(self):
        run = self.sound("status", "--json", commands={"pulseaudio": "true"})
        self.assertEqual(json.loads(run.stdout), {
            "ok": True, "setting": "on", "installed": True, "running": False,
            "server": "unix:" + self.socket_path})

    def test_sound_says_when_the_server_isnt_running(self):
        run = self.sound(commands={"pulseaudio": "true"})
        self.assertEqual(run.stdout, "Sound device: not running (mynx sound start starts it)\n")

    def test_sound_says_when_pulseaudio_isnt_installed(self):
        run = self.sound()
        self.assertEqual(run.stdout, "Sound device: not installed (mynx sound install installs it)\n")

    def test_sound_says_when_the_setting_is_off(self):
        off = json.loads(json.dumps(self.SETTINGS_ON))
        off["settings"][0]["value"] = "off"
        run = self.sound(commands={"pulseaudio": "true"}, settings=off)
        self.assertEqual(run.stdout, "Sound device: off (mynx set sound-device on turns it on)\n")

    def test_sound_start_asks_the_app(self):
        self.listen()
        run = self.sound("start")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.app.seen, ["sound-start"])

    def test_sound_start_waits_for_the_new_server_not_the_old_one(self):
        # The old Pulse answers until it has exited; its pid is in the pid file.
        self.write(os.path.join(self.tmp.name, "pid"), "111\n")
        self.listen()
        started = time.monotonic()
        run = self.sound("start", restart=1)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertGreaterEqual(time.monotonic() - started, 1)
        self.assertEqual(run.stdout, "Sound device: started\n")

    def test_sound_start_says_so_when_the_server_doesnt_come_up(self):
        self.write(os.path.join(self.tmp.name, "pid"), "111\n")
        run = self.sound("start", restart=None)
        self.assertEqual(run.returncode, 2)
        self.assertIn("server.log", run.stderr)

    def test_sound_install_shows_the_commands_and_asks_first(self):
        run = self.sound("install", stdin="n\n", commands={"apt-get": "echo apt-get $*"})
        self.assertIn("apt-get install -y --no-install-recommends pulseaudio", run.stdout)
        self.assertNotIn("apt-get update", run.stdout.split("Run it?")[1])
        self.assertEqual(run.returncode, 1)
        self.assertEqual(self.app.seen, [])

    def test_sound_install_installs_then_starts_the_device(self):
        self.listen()
        run = self.sound("install", "--yes", commands={"apt-get": "echo ran apt-get $*"})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("ran apt-get update", run.stdout)
        self.assertIn("ran apt-get install -y --no-install-recommends pulseaudio pulseaudio-utils "
                      "libasound2-plugins alsa-utils", run.stdout)
        self.assertEqual(self.app.seen, ["sound-start"])

    def test_sound_install_stops_when_apt_fails(self):
        run = self.sound("install", "--yes", commands={"apt-get": "exit 100"})
        self.assertEqual(run.returncode, 2)
        self.assertIn("failed", run.stderr)
        self.assertEqual(self.app.seen, [])

    def test_sound_usage(self):
        run = self.sound("loud")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx sound [status] | start | install [--yes]", run.stderr)

    # --- screen -------------------------------------------------------------

    def screen_status(self, **fields):
        """The app's screen-* answer: not paired, not linked, unless [fields] say."""
        answer = {"ok": True, "id": "aa" * 16, "name": "Pixel 10", "hosting": "auto", "listening": None,
                  "problem": None, "pairing": None, "place": "right", "connected": None, "lastEnd": None,
                  "paired": []}
        answer.update(fields)
        return answer

    NORD = {"id": "bb" * 16, "name": "Nord 2", "role": "screen", "since": 0}

    def test_screen_status_when_nothing_is_paired(self):
        self.start_app({"screen-status": self.screen_status()})
        run = self.mynx("screen")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Screen: not paired (mynx screen pair pairs another phone)\n")
        self.assertEqual(self.app.seen, ["screen-status"])

    def test_screen_status_of_a_linked_host(self):
        linked = {"id": "bb" * 16, "name": "Nord 2", "role": "screen", "since": 0,
                  "screen": {"width": 1080, "height": 2400, "density": 480, "rotation": 0}, "place": "left"}
        self.start_app({"screen-status": self.screen_status(listening=7391, connected=linked, paired=[self.NORD],
                                                            place="left")})
        run = self.mynx("screen", "status")
        self.assertEqual(run.stdout,
                         "Screen: linked with Nord 2, a screen of this phone (1080x2400, 480 dpi), on its left\n"
                         "Paired: Nord 2 (screen)\n"
                         "Listening on port 7391\n")

    def test_screen_status_of_a_screen_says_why_the_link_ended(self):
        host = {"id": "aa" * 16, "name": "Pixel 10", "role": "host", "since": 0}
        self.start_app({"screen-status": self.screen_status(name="Nord 2", paired=[host],
                                                            lastEnd="Pixel 10 didn't answer for 15 s")})
        run = self.mynx("screen", "status")
        self.assertEqual(run.stdout,
                         "Screen: not linked (Pixel 10 didn't answer for 15 s; mynx screen connect links again)\n"
                         "Paired: Pixel 10 (host)\n")

    def test_screen_status_as_json(self):
        answer = self.screen_status(paired=[self.NORD])
        self.start_app({"screen-status": answer})
        run = self.mynx("screen", "status", "--json")
        self.assertEqual(json.loads(run.stdout), answer)

    def test_screen_pair_on_the_host_shows_the_code_until_a_phone_pairs(self):
        line = {"code": "123 456", "name": "Pixel 10", "port": 7391, "addresses": ["192.168.1.10"], "wrong": 0}
        again = dict(line, code="654 321", wrong=1)
        self.start_app({"screen-pair": {"ok": True, "paired": self.NORD, "_lines": [line, again]}})
        run = self.mynx("screen", "pair")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout,
                         "Pairing code: 123 456\n"
                         "On the other phone (mynx dev or mynx, on the same Wi-Fi), run:\n"
                         "  mynx screen pair 123456\n"
                         "If it doesn't find this phone: mynx screen pair 123456 192.168.1.10\n"
                         "Waiting (Ctrl+C stops)…\n"
                         "A wrong code was tried (1 of 3). New code: 654 321 (mynx screen pair 654321)\n"
                         "Paired with Nord 2: it's this phone's screen now.\n")
        self.assertEqual(self.app.requests, [["screen-pair"]])

    def test_screen_pair_with_a_code_joins_the_host(self):
        host = {"id": "aa" * 16, "name": "Pixel 10", "role": "host"}
        self.start_app({"screen-join": {"ok": True, "paired": host}})
        run = self.mynx("screen", "pair", "123 456")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Paired with Pixel 10: this phone is its screen now.\n")
        self.assertEqual(self.app.requests, [["screen-join", "123 456"]])

    def test_screen_pair_with_a_code_and_an_address(self):
        self.start_app({"screen-join": {"ok": True, "paired": {"id": "aa" * 16, "name": "Pixel 10", "role": "host"}}})
        self.mynx("screen", "pair", "123456", "192.168.1.10")
        self.assertEqual(self.app.requests, [["screen-join", "123456", "192.168.1.10"]])

    def test_screen_pair_with_a_wrong_code_says_so(self):
        self.start_app({"screen-join": {"ok": False, "error": "wrong code: pairing failed (check the code the host shows)"}})
        run = self.mynx("screen", "pair", "000000")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: wrong code: pairing failed (check the code the host shows)\n")

    def test_screen_connect_disconnect_and_unpair(self):
        host = {"id": "aa" * 16, "name": "Pixel 10", "role": "host"}
        self.start_app({
            "screen-connect": {"ok": True, "connected": host},
            "screen-disconnect": self.screen_status(disconnected=True),
            "screen-unpair": self.screen_status(unpaired=["Pixel 10"]),
        })
        self.assertEqual(self.mynx("screen", "connect").stdout, "Linked with Pixel 10.\n")
        self.assertEqual(self.mynx("screen", "connect", "Pixel 10").stdout, "Linked with Pixel 10.\n")
        self.assertEqual(self.mynx("screen", "disconnect").stdout, "Screen: disconnected\n")
        self.assertEqual(self.mynx("screen", "unpair", "Pixel", "10").stdout,
                         "Unpaired Pixel 10 (pairing again needs a new code).\n")
        self.assertEqual(self.app.requests, [["screen-connect"], ["screen-connect", "Pixel 10"], ["screen-disconnect"],
                                             ["screen-unpair", "Pixel 10"]])

    def test_screen_place(self):
        self.start_app({"screen-place": lambda side: self.screen_status(place=side, asked=False)})
        run = self.mynx("screen", "place", "left")
        self.assertEqual(run.stdout, "The screen sits left of this phone.\n")
        self.assertEqual(self.app.requests, [["screen-place", "left"]])

    def test_screen_place_from_the_screen_asks_the_host(self):
        self.start_app({"screen-place": self.screen_status(asked=True)})
        run = self.mynx("screen", "place", "above")
        self.assertEqual(run.stdout, "Asked the host to put this phone above it.\n")

    ALIGN = {"ok": True, "phone": "Nord 2", "id": "bb" * 16, "offset": 1.5, "scale": 1.012, "default": False,
             "text": "offset +1.5 mm · scale 1.012"}

    def test_screen_align_shows_sets_and_resets(self):
        self.start_app({"screen-align": self.ALIGN})
        run = self.mynx("screen", "align")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Nord 2: offset +1.5 mm · scale 1.012\n")
        self.mynx("screen", "align", "offset", "1.5")
        self.mynx("screen", "align", "scale", "1.012")
        self.mynx("screen", "align", "reset")
        self.assertEqual(self.app.requests, [["screen-align"], ["screen-align", "offset", "1.5"],
                                             ["screen-align", "scale", "1.012"], ["screen-align", "reset"]])
        run = self.mynx("--json", "screen", "align")
        self.assertEqual(json.loads(run.stdout)["scale"], 1.012)

    def test_screen_align_says_when_its_the_default(self):
        self.start_app({"screen-align": dict(self.ALIGN, offset=0.0, scale=1.0, default=True,
                                             text="offset 0 mm · scale 1.000")})
        run = self.mynx("screen", "align", "reset")
        self.assertEqual(run.stdout, "Nord 2: offset 0 mm · scale 1.000 (as the phones' dpi say)\n")

    def test_screen_align_wants_a_number(self):
        self.start_app({})
        run = self.mynx("screen", "align", "offset")
        self.assertEqual(run.returncode, 2)
        self.assertIn("align", run.stderr)
        self.assertEqual(self.app.requests, [])

    LINKED = {"id": "bb" * 16, "name": "Nord 2", "role": "screen", "since": 0,
              "screen": {"width": 1080, "height": 2400, "density": 440, "rotation": 0}, "place": "right"}
    HERO = {"id": 1, "kind": "app", "name": "pixel-hero", "title": "Pixel Hero", "width": 1080, "height": 2400,
            "watched": True}

    def test_screen_send_an_app(self):
        answer = self.screen_status(connected=self.LINKED, screen={"id": 1, "title": "Pixel Hero", "name": "pixel-hero"},
                                    sent=[self.HERO], shown=[], typing=False)
        self.start_app({"screen-send": answer})
        run = self.mynx("screen", "send", "app", "pixel-hero")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Sent Pixel Hero to Nord 2 (mynx screen take 1 takes it back).\n")
        # An app is what's sent when nothing says what.
        self.mynx("screen", "send", "pixel-hero")
        self.assertEqual(self.app.requests, [["screen-send", "app", "pixel-hero"], ["screen-send", "app", "pixel-hero"]])

    def test_screen_send_the_desktop(self):
        desktop = dict(self.HERO, kind="desktop", name="desktop", title="Linux desktop")
        answer = self.screen_status(connected=self.LINKED, screen={"id": 1, "title": "Linux desktop", "name": "desktop"},
                                    sent=[desktop], shown=[], typing=False)
        self.start_app({"screen-send": answer})
        run = self.mynx("screen", "send", "desktop")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Sent Linux desktop to Nord 2 (mynx screen take 1 takes it back).\n")
        # An app called desktop is still an app.
        self.mynx("screen", "send", "app", "desktop")
        self.assertEqual(self.app.requests, [["screen-send", "desktop"], ["screen-send", "app", "desktop"]])
    BASH = {"id": 3, "kind": "terminal", "name": "2", "title": "bash", "columns": 48, "rows": 30}

    def test_screen_send_a_tab_by_number_new_or_this_one(self):
        answer = self.screen_status(connected=self.LINKED, screen={"id": 3, "kind": "terminal", "title": "bash", "name": "2"},
                                    sent=[self.BASH], shown=[], typing=False)
        self.start_app({"screen-send": answer})
        run = self.mynx("screen", "send", "tab", "2")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Sent bash to Nord 2 (mynx screen take 3 takes it back).\n")
        self.mynx("screen", "send", "tab", "new")
        # No number: the tab mynx runs in.
        self.mynx("screen", "send", "tab", env={"MYNX_SHELL": "7"})
        self.assertEqual(self.app.requests,
                         [["screen-send", "tab", "2"], ["screen-send", "tab", "new"], ["screen-send", "tab", "shell:7"]])

    def test_screen_send_tab_outside_a_tab_needs_its_number(self):
        self.start_app({})
        run = self.mynx("screen", "send", "tab")
        self.assertEqual(run.returncode, 2)
        self.assertIn("mynx screen send tab N", run.stderr)
        self.assertEqual(self.app.requests, [])

    def test_screen_send_refused(self):
        self.start_app({"screen-send": {"ok": False, "error": "no screen is linked (mynx screen connect on the other phone links it)"}})
        run = self.mynx("screen", "send", "app", "nope")
        self.assertEqual(run.returncode, 2)
        self.assertIn("no screen is linked", run.stderr)

    def test_screen_take_on_the_host_and_on_the_screen(self):
        self.start_app({"screen-take": self.screen_status(connected=self.LINKED, taken=[{"id": 1, "title": "Pixel Hero"}],
                                                          sent=[], shown=[], typing=False)})
        self.assertEqual(self.mynx("screen", "take").stdout, "Took back Pixel Hero.\n")
        self.assertEqual(self.mynx("screen", "take", "1").stdout, "Took back Pixel Hero.\n")
        self.assertEqual(self.app.requests, [["screen-take", "all"], ["screen-take", "1"]])

    def test_screen_take_on_the_screen_asks_the_host(self):
        host = dict(self.LINKED, name="Pixel 10", role="host")
        self.start_app({"screen-take": self.screen_status(name="Nord 2", connected=host, taken=[{"id": 1, "title": "Pixel Hero"}],
                                                          sent=[], shown=[], typing=False)})
        self.assertEqual(self.mynx("screen", "take", "all").stdout, "Asked Pixel 10 to take back Pixel Hero.\n")

    def test_screen_status_lists_what_is_sent_and_shown(self):
        notes = dict(self.HERO, id=2, name="notes", title="Notes", watched=False)
        self.start_app({"screen-status": self.screen_status(listening=7391, connected=self.LINKED, paired=[self.NORD],
                                                            sent=[self.HERO, notes, self.BASH], shown=[], typing=True)})
        run = self.mynx("screen")
        self.assertEqual(run.stdout,
                         "Screen: linked with Nord 2, a screen of this phone (1080x2400, 440 dpi), on its right\n"
                         "Sent there: 1 Pixel Hero (showing), 2 Notes, 3 bash (terminal)\n"
                         "Typing goes there (it was touched last)\n"
                         "Paired: Nord 2 (screen)\n"
                         "Listening on port 7391\n")

    def test_screen_status_on_the_screen_lists_what_the_host_sent(self):
        host = dict(self.LINKED, name="Pixel 10", role="host", place=None)
        self.start_app({"screen-status": self.screen_status(name="Nord 2", connected=host, paired=[dict(self.NORD, name="Pixel 10", role="host")],
                                                            sent=[], shown=[{"id": 1, "kind": "app", "title": "Pixel Hero", "watching": True},
                                                                                 {"id": 2, "kind": "terminal", "title": "bash"}],
                                                            typing=False)})
        run = self.mynx("screen")
        self.assertEqual(run.stdout,
                         "Screen: linked with Pixel 10, this phone is its screen (1080x2400, 440 dpi)\n"
                         "From Pixel 10: 1 Pixel Hero (showing), 2 bash (terminal)\n"
                         "Paired: Pixel 10 (host)\n")

    def test_screen_usage(self):
        self.start_app({})
        for args in (["place"], ["place", "behind"], ["unpair"], ["frobnicate"], ["disconnect", "x"],
                     ["send"], ["send", "tab", "1", "2"], ["send", "window", "x"], ["take", "1", "2"]):
            run = self.mynx("screen", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx screen", run.stderr)
        self.assertEqual(self.app.requests, [])

    # --- desktop ------------------------------------------------------------

    def desktop_status(self, **fields):
        """The app's desktop-* answer: nothing running, unless [fields] say."""
        answer = {"ok": True, "running": False, "display": None, "session": "xfce", "sessionRunning": False,
                  "socket": os.path.join(self.tmp.name, "X0"), "log": "/tmp/.mynx/desktop/x11.log", "problem": None,
                  "install": [], "restarting": False, "gaveUp": None}
        answer.update(fields)
        if answer["running"]:
            answer["display"] = ":0"
        return answer

    def x_server(self, after=0):
        """An X server's socket in the test's folder, [after] seconds from now."""
        def listen():
            server = socket.socket(socket.AF_UNIX)
            server.bind(os.path.join(self.tmp.name, "X0"))
            server.listen()
            self.addCleanup(server.close)
        timer = threading.Timer(after, listen)
        timer.start()
        self.addCleanup(timer.cancel)

    def test_desktop_status_says_what_runs(self):
        self.start_app({"desktop-status": self.desktop_status(running=True, sessionRunning=True)})
        run = self.mynx("desktop")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Desktop: running on DISPLAY=:0 (XFCE)\n")
        self.assertEqual(self.app.seen, ["desktop-status"])

    def test_desktop_status_of_the_x_server_alone(self):
        self.start_app({"desktop-status": self.desktop_status(running=True, session="none")})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.stdout, "Desktop: running on DISPLAY=:0 (the X server alone)\n")

    def test_desktop_status_says_when_the_session_has_ended(self):
        self.start_app({"desktop-status": self.desktop_status(running=True)})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.stdout, "Desktop: running on DISPLAY=:0; the XFCE session has ended "
                                     "(mynx desktop start starts it again)\n")

    def test_desktop_status_while_it_starts_again(self):
        self.start_app({"desktop-status": self.desktop_status(restarting=True)})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.stdout, "Desktop: stopped by itself, starting it again\n")

    def test_desktop_status_while_its_session_starts_again(self):
        self.start_app({"desktop-status": self.desktop_status(running=True, restarting=True)})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.stdout, "Desktop: running on DISPLAY=:0; the XFCE session ended, starting it again\n")

    def test_desktop_status_says_why_it_was_given_up_on(self):
        why = "the X server stopped 4 times in a row soon after starting, so it wasn't started again"
        self.start_app({"desktop-status": self.desktop_status(gaveUp=why)})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.stdout, f"Desktop: not running: {why} (mynx desktop start starts it)\n")

    def test_desktop_status_says_why_its_session_was_given_up_on(self):
        why = "the xfce session ended 4 times in a row soon after starting, so it wasn't started again"
        self.start_app({"desktop-status": self.desktop_status(running=True, gaveUp=why)})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.stdout, f"Desktop: running on DISPLAY=:0; {why} (mynx desktop start starts it again)\n")

    def test_desktop_status_when_stopped(self):
        self.start_app({"desktop-status": self.desktop_status()})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.stdout, "Desktop: not running (mynx desktop start starts it)\n")

    def test_desktop_status_says_what_stops_a_start(self):
        self.start_app({"desktop-status": self.desktop_status(problem="XFCE isn't installed: apt install xfce4")})
        run = self.mynx("desktop", "status")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Desktop: not running: XFCE isn't installed: apt install xfce4\n")

    def test_desktop_status_as_json(self):
        answer = self.desktop_status(running=True, sessionRunning=True)
        self.start_app({"desktop-status": answer})
        run = self.mynx("desktop", "status", "--json")
        self.assertEqual(json.loads(run.stdout), answer)

    def test_desktop_start_waits_for_the_x_server(self):
        self.x_server(after=0.5)
        self.start_app({"desktop-start": self.desktop_status(started=True, running=True, sessionRunning=True)})
        started = time.monotonic()
        run = self.mynx("desktop", "start")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertGreaterEqual(time.monotonic() - started, 0.5)
        self.assertEqual(run.stdout, "Desktop: started on DISPLAY=:0 (XFCE)\n")
        self.assertEqual(self.app.seen, ["desktop-start"])

    def test_desktop_start_when_it_runs(self):
        self.x_server()
        self.start_app({"desktop-start": self.desktop_status(started=False, running=True, session="none")})
        run = self.mynx("desktop", "start")
        self.assertEqual(run.stdout, "Desktop: already running on DISPLAY=:0 (the X server alone)\n")

    def test_desktop_start_says_so_when_the_x_server_doesnt_come_up(self):
        self.start_app({"desktop-start": self.desktop_status(started=True, running=True)})
        run = self.mynx("desktop", "start")
        self.assertEqual(run.returncode, 2)
        self.assertIn("the X server didn't start: see /tmp/.mynx/desktop/x11.log", run.stderr)

    def test_desktop_start_passes_on_the_refusal(self):
        self.start_app({"desktop-start": {"ok": False, "error": "this build of mynx has no X server yet"}})
        run = self.mynx("desktop", "start")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: this build of mynx has no X server yet\n")

    def test_desktop_start_as_json(self):
        self.x_server()
        answer = self.desktop_status(started=True, running=True, sessionRunning=True)
        self.start_app({"desktop-start": answer})
        run = self.mynx("desktop", "start", "--json")
        self.assertEqual(json.loads(run.stdout), answer)

    def test_desktop_stop(self):
        self.start_app({"desktop-stop": self.desktop_status(stopped=True)})
        run = self.mynx("desktop", "stop")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Desktop: stopped\n")
        self.assertEqual(self.app.seen, ["desktop-stop"])

    def test_desktop_stop_when_nothing_runs(self):
        self.start_app({"desktop-stop": self.desktop_status(stopped=False)})
        run = self.mynx("desktop", "stop")
        self.assertEqual(run.stdout, "Desktop: not running\n")

    def test_desktop_open_shows_it(self):
        self.start_app({"desktop-open": self.desktop_status(opened=True)})
        run = self.mynx("desktop", "open")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Desktop: opened (it starts if it isn't running)\n")
        self.assertEqual(self.app.seen, ["desktop-open"])

    def test_desktop_open_when_it_runs(self):
        self.start_app({"desktop-open": self.desktop_status(opened=True, running=True, sessionRunning=True)})
        run = self.mynx("desktop", "open")
        self.assertEqual(run.stdout, "Desktop: opened, running on DISPLAY=:0 (XFCE)\n")

    def test_desktop_open_passes_on_the_refusal(self):
        self.start_app({"desktop-open": {"ok": False, "error": "the app must be on screen to open the desktop"}})
        run = self.mynx("desktop", "open")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: the app must be on screen to open the desktop\n")

    def test_desktop_open_as_json(self):
        answer = self.desktop_status(opened=True)
        self.start_app({"desktop-open": answer})
        run = self.mynx("desktop", "open", "--json")
        self.assertEqual(json.loads(run.stdout), answer)

    def desktop_install(self, *args, missing, stdin="", apt="echo ran apt-get $*"):
        self.start_app({"desktop-status": self.desktop_status(install=missing)})
        path = self.fake_commands(**{"apt-get": apt})
        return self.mynx("desktop", "install", *args, input=stdin, env={"PATH": path})

    def test_desktop_install_shows_the_commands_and_asks_first(self):
        run = self.desktop_install(missing=["xfce4", "dbus-x11"], stdin="n\n")
        before, after = run.stdout.split("Run it?")
        self.assertIn("Installing what the desktop (XFCE) needs runs:", before)
        self.assertIn("  apt-get update\n  apt-get install -y --no-install-recommends xfce4 dbus-x11\n", before)
        self.assertNotIn("ran apt-get", run.stdout)
        self.assertIn("Not installed.", after)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(self.app.seen, ["desktop-status"])

    def test_desktop_install_installs_what_the_app_says_is_missing(self):
        run = self.desktop_install("--yes", missing=["xkb-data", "xfce4"])
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("ran apt-get update", run.stdout)
        self.assertIn("ran apt-get install -y --no-install-recommends xkb-data xfce4", run.stdout)
        self.assertIn("Desktop: installed. mynx desktop start starts it", run.stdout)

    def test_desktop_install_with_nothing_missing_changes_nothing(self):
        run = self.desktop_install(missing=[])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Desktop: everything it needs (XFCE) is installed\n")

    def test_desktop_install_stops_when_apt_fails(self):
        run = self.desktop_install("--yes", missing=["xfce4"], apt="exit 100")
        self.assertEqual(run.returncode, 2)
        self.assertIn("'apt-get update' failed (exit 100)", run.stderr)

    def test_desktop_usage(self):
        for args in (["install", "--now"], ["install", "--json"], ["start", "now"], ["open", "now"]):
            run = self.mynx("desktop", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn("usage: mynx desktop [status] | open | start | stop | install [--yes]", run.stderr + run.stdout)
        run = self.mynx("desktop", "begin")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx desktop [status] | open | start | stop", run.stderr)

    # --- audio --------------------------------------------------------------

    def test_audio_play_waits_for_the_end_quietly(self):
        self.start_app({"audio-play": {"ok": True, "file": "/srv/a.mp3", "seconds": 3.3}})
        run = self.mynx("audio", "play", "a.mp3", cwd="/srv")
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", ""))
        self.assertEqual(self.app.requests, [["audio-play", "/srv/a.mp3"]])
        self.assertEqual(json.loads(self.mynx("audio", "play", "/srv/a.mp3", "--json").stdout),
                         {"ok": True, "file": "/srv/a.mp3", "seconds": 3.3})

    def test_audio_play_stops_quietly_on_ctrl_c(self):
        self.start_app({"audio-play": {"ok": True, "_lines": [], "_hold": True}})
        proc = self.popen("audio", "play", "/srv/a.mp3")
        self.wait_for_request()
        time.sleep(0.2)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual((proc.returncode, out, err), (130, "", ""))
        self.assertTrue(self.app.cancelled)

    def test_audio_record_for_some_seconds(self):
        self.start_app({"audio-record": {"ok": True, "_lines": [{"recording": True}],
                                         "file": "/srv/a.wav", "bytes": 160_044, "seconds": 5}})
        run = self.mynx("audio", "record", "a.wav", "--seconds", "5", "--rate", "16000", cwd="/srv")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, "Recording to /srv/a.wav for 5 s\n")
        self.assertEqual(run.stdout, "Saved /srv/a.wav (156 KB, 5 s)\n")
        self.assertEqual(self.app.requests, [["audio-record", "/srv/a.wav", "seconds=5", "rate=16000"]])
        run = self.mynx("audio", "record", "/srv/a.wav", "--json")
        self.assertEqual(run.stderr, "")
        self.assertEqual(json.loads(run.stdout), {"ok": True, "file": "/srv/a.wav", "bytes": 160_044, "seconds": 5})

    def test_audio_record_until_ctrl_c_says_what_it_saved(self):
        saved = {"ok": True, "file": "/srv/a.m4a", "bytes": 48_000, "seconds": 2.5}
        self.start_app({"audio-record": {"ok": True, "_lines": [{"recording": True}], "_hold": True,
                                         "_stopped": saved}})
        proc = self.popen("audio", "record", "/srv/a.m4a")
        self.wait_for_request()
        time.sleep(0.3)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=10)
        self.assertEqual(err, "Recording to /srv/a.m4a: Ctrl+C stops\n")
        self.assertEqual((proc.returncode, out), (0, "Saved /srv/a.m4a (47 KB, 2.5 s)\n"))
        self.assertTrue(self.app.cancelled)

    def test_audio_says_why_it_couldnt(self):
        self.start_app({"audio-record": {"ok": False, "error": "the microphone is off (mynx set android-microphone on)"}})
        run = self.mynx("audio", "record", "/srv/a.m4a")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, "mynx: the microphone is off (mynx set android-microphone on)\n")

    def test_audio_usage(self):
        usage = "usage: mynx audio play FILE | record FILE [--seconds N] [--rate HZ]"
        for args in [(), ("play",), ("play", "a", "b"), ("play", "a", "--seconds", "2"), ("record",),
                     ("record", "a.m4a", "--seconds"), ("record", "a.m4a", "--loud"), ("stop",)]:
            run = self.mynx("audio", *args)
            self.assertEqual(run.returncode, 2, args)
            self.assertIn(usage, run.stderr, args)

    # --- share --------------------------------------------------------------

    def test_share_sends_the_files_full_paths(self):
        self.start_app({"share": {"ok": True, "count": 2}})
        run = self.mynx("share", "a.jpg", "/srv/b c.txt", cwd=self.tmp.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Sharing 2 files: pick an app on the phone\n")
        self.assertEqual(self.app.requests, [["share", os.path.join(self.tmp.name, "a.jpg"), "/srv/b c.txt"]])

    def test_share_one_file(self):
        self.start_app({"share": {"ok": True, "count": 1}})
        self.assertEqual(self.mynx("share", "/a").stdout, "Sharing 1 file: pick an app on the phone\n")

    def test_share_text_from_words_or_stdin(self):
        self.start_app({"share-text": {"ok": True}})
        run = self.mynx("share", "--text", "50%", "off")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "Sharing 7 characters: pick an app on the phone\n")
        self.assertEqual(self.mynx("share", "--text", input="a\nb\n").returncode, 0)
        self.assertEqual(self.app.requests, [["share-text", "50%25%20off"], ["share-text", "a%0Ab%0A"]])

    def test_share_says_why_it_couldnt(self):
        self.start_app({"share": {"ok": False, "error": "no such file: /a"}})
        run = self.mynx("share", "/a")
        self.assertEqual(run.returncode, 2)
        self.assertIn("no such file: /a", run.stderr)

    def test_share_refuses_names_with_line_breaks(self):
        run = self.mynx("share", "/a\nb")
        self.assertEqual(run.returncode, 2)
        self.assertIn("can't share a file whose name has a line break", run.stderr)

    def test_share_needs_files_or_text(self):
        run = self.mynx("share")
        self.assertEqual(run.returncode, 2)
        self.assertIn("usage: mynx share FILE... | --text [TEXT]", run.stderr)

    def test_install_apk_says_why_it_failed(self):
        self.start_app({"install-apk": {"ok": False, "error": "the app must be on screen to open the installer"}})
        run = self.mynx("install-apk", "/tmp/app.apk")
        self.assertEqual(run.returncode, 2)
        self.assertIn("the app must be on screen to open the installer", run.stderr)

    def test_install_apk_needs_one_file(self):
        self.assertIn("usage: mynx install-apk FILE", self.mynx("install-apk").stderr)

    def test_install_apk_is_in_help(self):
        # For apps built in Debian, in every build of the app.
        self.assertIn("  install-apk  install-apk FILE: open Android's installer for an APK", self.mynx("help").stdout)

    def test_help_lines_up_every_command(self):
        lines = self.mynx("help").stdout.split("Commands:\n")[1].split("\n\n")[0].splitlines()
        starts = {len(line) - len(line.lstrip()) if line.lstrip().startswith("|")
                  else len(line) - len(line[2:].split(" ", 1)[1].lstrip()) for line in lines}
        self.assertEqual(len(starts), 1, lines)


if __name__ == "__main__":
    unittest.main()
