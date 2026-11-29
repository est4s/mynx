package io.github.est4s.terminal.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class SettingsTest {
    @Test
    fun `no file means the defaults`() {
        assertEquals(ParsedSettings(Settings(), emptyList()), parseSettings(""))
        assertEquals(Settings(fontSize = 12, font = "default", cursorStyle = "block", cursorBlink = false), Settings())
    }

    @Test
    fun `reads key = value lines, ignoring comments and blank lines`() {
        val parsed = parseSettings(
            """
            # my settings
            font-size = 16
            cursor-style=bar
              cursor-blink = on
            font = /usr/share/fonts/truetype/hack/Hack-Regular.ttf
            """.trimIndent()
        )

        assertEquals(emptyList(), parsed.problems)
        assertEquals(Settings(16, "/usr/share/fonts/truetype/hack/Hack-Regular.ttf", "bar", true), parsed.settings)
    }

    @Test
    fun `bad lines are reported and keep the default`() {
        val parsed = parseSettings(
            """
            font-size = huge
            font-size = 99
            cursor-style = blob
            cursor-blink = maybe
            colour = red
            nonsense
            font = Hack.ttf
            """.trimIndent()
        )

        assertEquals(Settings(), parsed.settings)
        assertEquals(
            listOf(
                "line 1: font-size must be a whole number from 6 to 40",
                "line 2: font-size must be a whole number from 6 to 40",
                "line 3: cursor-style must be one of: block, underline, bar",
                "line 4: cursor-blink must be one of: on, off",
                "line 5: unknown setting 'colour'",
                "line 6: expected key = value",
                "line 7: font must be 'default' or the full path of a .ttf or .otf file",
            ),
            parsed.problems,
        )
    }

    @Test
    fun `every setting is described, with its default`() {
        assertEquals(
            listOf("font-size", "font", "cursor-style", "cursor-blink", "agent-notify", "agent-notify-after", "undo-keep",
                "android-clipboard", "android-share", "android-location", "android-sensors", "android-camera",
                "android-microphone", "android-bluetooth", "sound-device", "share-folder", "tab-swipe", "wakelock",
                "update-check", "serial-preload", "serial-names", "view", "desktop", "desktop-touch", "screen-host", "screen-port", "screen-place",
                "screen-fps", "screen-bitrate", "screen-desktop", "chat-mode", "chat-model", "open-pictures", "open-markdown", "open-code", "open-text", "open-audio", "open-video", "open-pdf", "open-html"),
            SETTINGS.map { it.key },
        )
        SETTINGS.forEach { assertTrue(it.description.isNotBlank(), it.key) }
        assertEquals(listOf("block", "underline", "bar"), SETTINGS.single { it.key == "cursor-style" }.choices)
        assertEquals("12", SETTINGS.single { it.key == "font-size" }.default)
    }

    @Test
    fun `values reads each setting as text`() {
        assertEquals(
            mapOf(
                "font-size" to "14", "font" to "default", "cursor-style" to "block", "cursor-blink" to "on",
                "agent-notify" to "off", "agent-notify-after" to "45", "undo-keep" to "3",
                "android-clipboard" to "off", "android-share" to "off", "android-location" to "off",
                "android-sensors" to "off", "android-camera" to "off", "android-microphone" to "off",
                "android-bluetooth" to "off",
                "sound-device" to "off", "share-folder" to "/srv/in", "tab-swipe" to "off",
                "wakelock" to "on", "update-check" to "off", "serial-preload" to "off", "serial-names" to "off", "view" to "terminal",
                "desktop" to "none", "desktop-touch" to "direct",
                "screen-host" to "off", "screen-port" to "8000", "screen-place" to "above",
                "screen-fps" to "30", "screen-bitrate" to "12", "screen-desktop" to "span",
                "chat-mode" to "plan", "chat-model" to "opus",
                "open-pictures" to "android", "open-markdown" to "mynx", "open-code" to "android",
                "open-text" to "mynx", "open-audio" to "android", "open-video" to "android",
                "open-pdf" to "android", "open-html" to "mynx",
            ),
            Settings(fontSize = 14, cursorBlink = true, agentNotify = false, agentNotifyAfter = 45, undoKeep = 3,
                androidClipboard = false, androidShare = false, androidLocation = false, androidSensors = false,
                androidCamera = false, androidMicrophone = false, androidBluetooth = false, soundDevice = false, shareFolder = "/srv/in", tabSwipe = false,
                wakelock = Wakelock.ON, updateCheck = false, serialPreload = false, serialNames = false, view = AppView.TERMINAL,
                desktop = DesktopSession.NONE, desktopTouch = DesktopTouch.DIRECT,
                screenHost = ScreenHosting.OFF, screenPort = 8000, screenPlace = ScreenSide.ABOVE,
                screenFps = 30, screenBitrate = 12, screenDesktop = ScreenDesktopMode.SPAN, chatMode = "plan", chatModel = "opus",
                openPictures = OpenWith.ANDROID, openCode = OpenWith.ANDROID, openAudio = OpenWith.ANDROID,
                openVideo = OpenWith.ANDROID, openPdf = OpenWith.ANDROID).values(),
        )
    }

    @Test
    fun `setting a value replaces its line and keeps everything else`() {
        val text = "# mine\nfont-size = 12  \ncursor-style = bar\n"

        assertEquals("# mine\nfont-size = 16\ncursor-style = bar\n", setSetting(text, "font-size", "16").getOrThrow())
    }

    @Test
    fun `setting a value missing from the file adds it at the end`() {
        assertEquals("# mine\ncursor-blink = on\n", setSetting("# mine", "cursor-blink", "on").getOrThrow())
    }

    @Test
    fun `setting a value in a new file starts it with a header`() {
        val text = setSetting(null, "font-size", "14").getOrThrow()

        assertTrue(text.startsWith("# "), text)
        assertTrue(text.endsWith("\nfont-size = 14\n"), text)
        assertEquals(Settings(fontSize = 14), parseSettings(text).settings)
    }

    @Test
    fun `setting a duplicated key keeps only the new value`() {
        assertEquals("font-size = 8\n", setSetting("font-size = 12\nfont-size = 20\n", "font-size", "8").getOrThrow())
    }

    @Test
    fun `refuses unknown keys and bad values, with the reason`() {
        assertEquals("unknown setting 'colour' (mynx settings lists them)",
            setSetting("", "colour", "red").exceptionOrNull()?.message)
        assertEquals("font-size must be a whole number from 6 to 40",
            setSetting("", "font-size", "100").exceptionOrNull()?.message)
    }

    @Test
    fun `unsetting removes a setting's lines and keeps the rest`() {
        assertEquals("# mine\ncursor-style = bar\n",
            unsetSetting("# mine\nfont-size = 16\ncursor-style = bar\nfont-size = 8\n", "font-size").getOrThrow())
        assertEquals("font-size = 16\n", unsetSetting("font-size = 16\n", "cursor-blink").getOrThrow())
        assertEquals("unknown setting 'x' (mynx settings lists them)", unsetSetting("", "x").exceptionOrNull()?.message)
    }

    @Test
    fun `agent notifications are on by default, for turns of 30 seconds or more`() {
        assertEquals(true, Settings().agentNotify)
        assertEquals(30, Settings().agentNotifyAfter)
    }

    @Test
    fun `reads and checks the agent notification settings`() {
        val parsed = parseSettings("agent-notify = off\nagent-notify-after = 0\nagent-notify-after = soon\nagent-notify-after = 9999\n")

        assertEquals(Settings(agentNotify = false, agentNotifyAfter = 0), parsed.settings)
        assertEquals(
            listOf(
                "line 3: agent-notify-after must be a whole number of seconds from 0 to 3600",
                "line 4: agent-notify-after must be a whole number of seconds from 0 to 3600",
            ),
            parsed.problems,
        )
    }

    @Test
    fun `undo keeps one step by default, up to 20`() {
        assertEquals(1, Settings().undoKeep)
        val parsed = parseSettings("undo-keep = 0\nundo-keep = 21\n")
        assertEquals(0, parsed.settings.undoKeep)
        assertEquals(listOf("line 2: undo-keep must be a whole number from 0 to 20"), parsed.problems)
    }

    @Test
    fun `clipboard access is on by default and can be turned off`() {
        assertTrue(Settings().androidClipboard)
        val parsed = parseSettings("android-clipboard = off\nandroid-clipboard = maybe\n")
        assertFalse(parsed.settings.androidClipboard)
        assertEquals(listOf("line 2: android-clipboard must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `sharing is on by default and can be turned off`() {
        assertTrue(Settings().androidShare)
        val parsed = parseSettings("android-share = off\nandroid-share = yes\n")
        assertFalse(parsed.settings.androidShare)
        assertEquals(listOf("line 2: android-share must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `location is on by default and can be turned off`() {
        assertTrue(Settings().androidLocation)
        val parsed = parseSettings("android-location = off\nandroid-location = gps\n")
        assertFalse(parsed.settings.androidLocation)
        assertEquals(listOf("line 2: android-location must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `the camera is on by default and can be turned off`() {
        assertTrue(Settings().androidCamera)
        val parsed = parseSettings("android-camera = off\nandroid-camera = maybe\n")
        assertFalse(parsed.settings.androidCamera)
        assertEquals(listOf("line 2: android-camera must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `Bluetooth is on by default and can be turned off`() {
        assertTrue(Settings().androidBluetooth)
        val parsed = parseSettings("android-bluetooth = off\nandroid-bluetooth = maybe\n")
        assertFalse(parsed.settings.androidBluetooth)
        assertEquals(listOf("line 2: android-bluetooth must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `the Bluetooth setting says it covers serial ports and Bluetooth LE`() {
        val description = SETTINGS.single { it.key == "android-bluetooth" }.description
        assertTrue("mynx bt" in description && "mynx ble" in description && "Bluetooth LE" in description, description)
    }

    @Test
    fun `the microphone is on by default and can be turned off`() {
        assertTrue(Settings().androidMicrophone)
        val parsed = parseSettings("android-microphone = off\nandroid-microphone = muted\n")
        assertFalse(parsed.settings.androidMicrophone)
        assertEquals(listOf("line 2: android-microphone must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `swiping between tabs is on by default and can be turned off`() {
        assertTrue(Settings().tabSwipe)
        val parsed = parseSettings("tab-swipe = off\ntab-swipe = maybe\n")
        assertFalse(parsed.settings.tabSwipe)
        assertEquals(listOf("line 2: tab-swipe must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `the view is touch by default, or the terminal`() {
        assertEquals(AppView.TOUCH, Settings().view)
        assertEquals("touch", SETTINGS.single { it.key == "view" }.default)
        assertEquals(listOf("terminal", "touch"), SETTINGS.single { it.key == "view" }.choices)
        assertEquals(AppView.TERMINAL, parseSettings("view = terminal\n").settings.view)
        val parsed = parseSettings("view = terminal\nview = phone\n")
        assertEquals(AppView.TERMINAL, parsed.settings.view)
        assertEquals(listOf("line 2: view must be one of: terminal, touch"), parsed.problems)
    }

    @Test
    fun `a view of desktop, from before the desktop opened from either view, is the default, and says why`() {
        val parsed = parseSettings("view = desktop\n")
        assertEquals(AppView.TOUCH, parsed.settings.view)
        assertEquals(
            listOf("line 1: view = desktop is gone: the desktop now opens from either view " +
                "(Linux desktop in the menu, or mynx desktop open), so touch view shows; set terminal or touch"),
            parsed.problems,
        )
        assertTrue(setSetting(null, "view", "desktop").isFailure)
    }

    @Test
    fun `the desktop is XFCE by default, or none for the X server alone`() {
        assertEquals(DesktopSession.XFCE, Settings().desktop)
        assertEquals("xfce", SETTINGS.single { it.key == "desktop" }.default)
        assertEquals(listOf("xfce", "none"), SETTINGS.single { it.key == "desktop" }.choices)
        val parsed = parseSettings("desktop = none\ndesktop = gnome\n")
        assertEquals(DesktopSession.NONE, parsed.settings.desktop)
        assertEquals(listOf("line 2: desktop must be one of: xfce, none"), parsed.problems)
    }

    @Test
    fun `touch on the desktop is a touchpad by default, or direct taps`() {
        assertEquals(DesktopTouch.TOUCHPAD, Settings().desktopTouch)
        assertEquals("touchpad", SETTINGS.single { it.key == "desktop-touch" }.default)
        assertEquals(listOf("touchpad", "direct"), SETTINGS.single { it.key == "desktop-touch" }.choices)
        val parsed = parseSettings("desktop-touch = direct\ndesktop-touch = mouse\n")
        assertEquals(DesktopTouch.DIRECT, parsed.settings.desktopTouch)
        assertEquals(listOf("line 2: desktop-touch must be one of: touchpad, direct"), parsed.problems)
    }

    @Test
    fun `the extended screen's host listens while paired, on 7391, the screen on its right`() {
        val defaults = Settings()
        assertEquals(ScreenHosting.AUTO, defaults.screenHost)
        assertEquals(7391, defaults.screenPort)
        assertEquals(ScreenSide.RIGHT, defaults.screenPlace)
        assertEquals(listOf("auto", "off"), SETTINGS.single { it.key == "screen-host" }.choices)
        assertEquals(listOf("left", "right", "above", "below"), SETTINGS.single { it.key == "screen-place" }.choices)
        val parsed = parseSettings("screen-port = 80\nscreen-port = 9000\nscreen-place = behind\nscreen-host = off\n")
        assertEquals(9000, parsed.settings.screenPort)
        assertEquals(ScreenHosting.OFF, parsed.settings.screenHost)
        assertEquals(
            listOf("line 1: screen-port must be a whole number from 1024 to 65535",
                "line 3: screen-place must be one of: left, right, above, below"),
            parsed.problems,
        )
    }

    @Test
    fun `the desktop on the other phone is a monitor of its own unless set to span`() {
        assertEquals(ScreenDesktopMode.EXTEND, Settings().screenDesktop)
        val parsed = parseSettings("screen-desktop = wide\nscreen-desktop = span\n")
        assertEquals(ScreenDesktopMode.SPAN, parsed.settings.screenDesktop)
        assertEquals(listOf("line 1: screen-desktop must be one of: extend, span"), parsed.problems)
    }

    @Test
    fun `a sent screen goes at 60 frames a second and 8 Mbit-s, unless set`() {
        val defaults = Settings()
        assertEquals(60, defaults.screenFps)
        assertEquals(8, defaults.screenBitrate)
        val parsed = parseSettings("screen-fps = 0\nscreen-fps = 121\nscreen-fps = 90\nscreen-bitrate = 0\nscreen-bitrate = 41\nscreen-bitrate = 20\n")
        assertEquals(90, parsed.settings.screenFps)
        assertEquals(20, parsed.settings.screenBitrate)
        assertEquals(
            listOf("line 1: screen-fps must be a whole number from 10 to 120",
                "line 2: screen-fps must be a whole number from 10 to 120",
                "line 4: screen-bitrate must be a whole number of Mbit/s from 1 to 40",
                "line 5: screen-bitrate must be a whole number of Mbit/s from 1 to 40"),
            parsed.problems,
        )
    }

    @Test
    fun `chat-mode is auto by default and takes the modes Chat offers`() {
        assertEquals("auto", Settings().chatMode)
        assertEquals("auto", SETTINGS.single { it.key == "chat-mode" }.default)
        assertEquals(listOf("auto", "default", "plan", "acceptEdits"), SETTINGS.single { it.key == "chat-mode" }.choices)
        val parsed = parseSettings("chat-mode = acceptEdits\nchat-mode = bypassPermissions\n")
        assertEquals("acceptEdits", parsed.settings.chatMode)
        assertEquals(listOf("line 2: chat-mode must be one of: auto, default, plan, acceptEdits"), parsed.problems)
    }

    @Test
    fun `chat-model is Claude's own default unless a model is named`() {
        assertEquals("default", Settings().chatModel)
        assertEquals("default", SETTINGS.single { it.key == "chat-model" }.default)
        assertEquals("claude-opus-5-5[1m]", parseSettings("chat-model = claude-opus-5-5[1m]\n").settings.chatModel)
        val parsed = parseSettings("chat-model = sonnet\nchat-model = two words\n")
        assertEquals("sonnet", parsed.settings.chatModel)
        assertEquals(listOf("line 2: chat-model must be a model's name, like opus or claude-sonnet-5-5, or default"), parsed.problems)
    }

    @Test
    fun `the wakelock is auto by default and can be on or off`() {
        assertEquals(Wakelock.AUTO, Settings().wakelock)
        assertEquals("auto", SETTINGS.single { it.key == "wakelock" }.default)
        assertEquals(listOf("auto", "on", "off"), SETTINGS.single { it.key == "wakelock" }.choices)
        val parsed = parseSettings("wakelock = on\nwakelock = always\n")
        assertEquals(Wakelock.ON, parsed.settings.wakelock)
        assertEquals(listOf("line 2: wakelock must be one of: auto, on, off"), parsed.problems)
        assertEquals(Wakelock.OFF, parseSettings("wakelock = off\n").settings.wakelock)
    }

    @Test
    fun `auto holds the wakelock only while a service runs`() {
        assertTrue(Wakelock.AUTO.held(servicesRunning = true))
        assertFalse(Wakelock.AUTO.held(servicesRunning = false))
        assertTrue(Wakelock.ON.held(servicesRunning = false))
        assertFalse(Wakelock.OFF.held(servicesRunning = true))
    }

    @Test
    fun `auto also holds the wakelock while a chat turn runs, off never`() {
        assertTrue(Wakelock.AUTO.held(servicesRunning = false, chatRunning = true))
        assertFalse(Wakelock.AUTO.held(servicesRunning = false, chatRunning = false))
        assertFalse(Wakelock.OFF.held(servicesRunning = false, chatRunning = true))
    }

    @Test
    fun `update checks are on by default and can be turned off`() {
        assertTrue(Settings().updateCheck)
        assertEquals("on", SETTINGS.single { it.key == "update-check" }.default)
        val parsed = parseSettings("update-check = off\nupdate-check = weekly\n")
        assertFalse(parsed.settings.updateCheck)
        assertEquals(listOf("line 2: update-check must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `the serial preload is on by default and can be turned off`() {
        assertTrue(Settings().serialPreload)
        assertEquals("on", SETTINGS.single { it.key == "serial-preload" }.default)
        val parsed = parseSettings("serial-preload = off\nserial-preload = maybe\n")
        assertFalse(parsed.settings.serialPreload)
        assertEquals(listOf("line 2: serial-preload must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `serial port names are on by default and can be turned off`() {
        assertTrue(Settings().serialNames)
        assertEquals("on", SETTINGS.single { it.key == "serial-names" }.default)
        val parsed = parseSettings("serial-names = off\nserial-names = yes\n")
        assertFalse(parsed.settings.serialNames)
        assertEquals(listOf("line 2: serial-names must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `the sound device is on by default and can be turned off`() {
        assertTrue(Settings().soundDevice)
        val parsed = parseSettings("sound-device = off\nsound-device = loud\n")
        assertFalse(parsed.settings.soundDevice)
        assertEquals(listOf("line 2: sound-device must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `sensors are on by default and can be turned off`() {
        assertTrue(Settings().androidSensors)
        val parsed = parseSettings("android-sensors = off\nandroid-sensors = some\n")
        assertFalse(parsed.settings.androidSensors)
        assertEquals(listOf("line 2: android-sensors must be one of: on, off"), parsed.problems)
    }

    @Test
    fun `shared files go to ~ Shared unless another folder is set`() {
        assertEquals("~/Shared", Settings().shareFolder)
        val parsed = parseSettings("share-folder = /srv/in\nshare-folder = ~/a b\nshare-folder = Shared\nshare-folder = ~\n")
        assertEquals("~/a b", parsed.settings.shareFolder)
        val error = "share-folder must be a full path or start with ~/"
        assertEquals(listOf("line 3: $error", "line 4: $error"), parsed.problems)
    }

    @Test
    fun `files open in mynx's viewers by default, or in another app`() {
        val keys = listOf("open-pictures", "open-markdown", "open-code", "open-text", "open-audio", "open-video", "open-pdf", "open-html")
        for (key in keys) {
            assertEquals("mynx", SETTINGS.single { it.key == key }.default, key)
            assertEquals(listOf("mynx", "android"), SETTINGS.single { it.key == key }.choices, key)
            assertEquals("mynx", Settings().values().getValue(key), key)
        }
        val parsed = parseSettings("open-code = android\nopen-audio = android\nopen-video = vlc\n")
        assertEquals(OpenWith.ANDROID, parsed.settings.openCode)
        assertEquals(OpenWith.ANDROID, parsed.settings.openAudio)
        assertEquals(OpenWith.MYNX, parsed.settings.openVideo)
        assertEquals(listOf("line 3: open-video must be one of: mynx, android"), parsed.problems)
        val more = parseSettings("open-pdf = android\nopen-html = android\n").settings
        assertEquals(OpenWith.ANDROID, more.openPdf)
        assertEquals(OpenWith.ANDROID, more.openHtml)
    }
}
