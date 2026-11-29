package io.github.est4s.terminal.core

import java.io.File
import java.nio.file.Files
import java.nio.file.attribute.PosixFilePermission

/** Which menu [HomeMenus.items] starts at. */
const val HOME_MAIN = "main"

private const val SERVICE_MENU = "service:"
private const val LABEL_MAX = 20
private const val LABEL_LINES = 5
private const val LABEL_BYTES = 4096
private val GAME_DIRS = listOf("/opt/neon-games", "games")
private val GAME_PICTURES = listOf("png", "webp", "jpg", "jpeg")
private val AGENTS = listOf("claude" to "Claude Code", "codex" to "Codex", "gemini" to "Gemini CLI")
// The one agent touch mode opens as a chat; the others run in a tab.
private const val CHAT_AGENT = "claude"
private val AGENT_DIRS = listOf(".local/bin", "/usr/local/bin", "/usr/bin", "/bin")
/**
 * Where an agent's [command] is in Debian (a Debian path), or null when it
 * isn't installed: the same lookup for the menus and for running it.
 */
fun agentBinary(apps: WebApps, command: String): String? =
    AGENT_DIRS.map { dir -> (if (dir.startsWith("/")) dir else "${apps.guestHome}/$dir") + "/$command" }
        .firstOrNull { apps.resolve(it)?.let(apps::host)?.isFile == true }

private val LABEL_LINE = Regex("""^#\s*label:\s*(.*\S)""")
private val BUILT_IN_MENU = listOf(
    "Shell" to "shell", "AI agents" to "agents", "Services" to "services", "Apps" to "apps",
    "Games" to "games", "Files" to "files", "Linux desktop" to "desktop", "Settings" to "settings",
)
private val EXECUTE_BITS = setOf(
    PosixFilePermission.OWNER_EXECUTE, PosixFilePermission.GROUP_EXECUTE, PosixFilePermission.OTHERS_EXECUTE,
)

/** What tapping a [HomeItem] does. */
sealed interface HomeAction {
    /** Opens the list [HomeMenus.items] gives for [name]. */
    data class Menu(val name: String) : HomeAction
    /** A new tab running [command]. */
    data class Tab(val command: List<String>) : HomeAction
    /** The Chat screen, with the agent [agent]. */
    data class Chat(val agent: String) : HomeAction
    /** The web app [name]'s screen. */
    data class App(val name: String) : HomeAction
    /** A new tab with a shell. */
    data object Shell : HomeAction
    /** A line that says something, like "(no apps yet)". */
    data object None : HomeAction
    /** [op] on the background service [name]: [ServiceManager.act]. */
    data class Service(val name: String, val op: ServiceOp) : HomeAction
    /**
     * The `mynx` request [request] (`set`, `theme-set`, `undo`), run in the app; [back]: then one list up;
     * [open]: then the list of that name, one down. [confirm] is asked first (Unpair).
     */
    data class Config(
        val request: String,
        val args: List<String>,
        val back: Boolean = false,
        val open: String? = null,
        val confirm: String? = null,
    ) : HomeAction
    /**
     * Asks for a line of text, starting from [value]; [homeInputAction] says what it then does.
     * [numeric]: digits only (a pairing code); [button]: the button's label, if not Save.
     */
    data class Input(
        val title: String,
        val value: String,
        val note: String?,
        val target: String,
        val numeric: Boolean = false,
        val button: String? = null,
    ) : HomeAction
    /** Opens [url] in the browser. */
    data class Link(val url: String) : HomeAction
    /** Touch mode's file manager, at [folder] (a Debian path; see FileBrowser.kt). nnn is "Files (nnn)" in Terminal apps. */
    data class Files(val folder: String) : HomeAction
    /** The Linux desktop (desktop mode), over the screen it's opened from, which Back returns to. */
    data object Desktop : HomeAction
    /** On the screen (the other phone): shows stream [id], a screen the host sent. */
    data class ScreenShow(val id: Int) : HomeAction
}

/** The list of what the host can send to its screen, and what's there to take back. */
const val SCREEN_SEND_MENU = "screen-send"

/**
 * The extended screen's link, for Home: the other phone's [peer] name,
 * this phone's [role], the screens and terminals it [sent] (on the host)
 * and those [shown] from the host (on the screen), and the host's own
 * terminal [tabs]' titles, in order, to send; [desktop]: the host's
 * desktop runs and isn't sent, so it can be.
 */
data class ScreenHome(
    val peer: String,
    val role: ScreenRole,
    val sent: List<ScreenRef>,
    val shown: List<ScreenRef>,
    val desktop: Boolean = false,
    val tabs: List<String> = emptyList(),
)

/**
 * How a [HomeItem] is drawn: a row to tap, a heading, a paragraph, a label with its value,
 * a pairing code shown big, or a paragraph that says what went wrong.
 */
enum class HomeRow { BUTTON, SECTION, TEXT, INFO, CODE, ERROR }

/**
 * A background service as Home lists it, from [ServiceManager.homeServices].
 * [state] is `mynx service list`'s word (so one waiting to restart is
 * "stopped", as in the terminal's list); [saved] is false for an unsaved
 * one, whose [autostart] means nothing.
 */
data class HomeService(val name: String, val state: String, val saved: Boolean, val autostart: Boolean)

/** The picture before a [HomeItem]'s label. */
sealed interface HomeLogo {
    /** A picture or a letter tile: a web app's home screen shortcut's ([appShortcut]), or a game's ([gameLogo]). */
    data class Tile(val shortcut: AppShortcut) : HomeLogo
    /** The Terminal apps folder's. */
    data object Terminal : HomeLogo
    /** Linux desktop's: a screen. */
    data object Desktop : HomeLogo
}

/**
 * A row of a Home list: [detail] is its value, shown after the label;
 * [checked], the choice in use; [swatch], a theme's colours (ARGB);
 * [logo], the picture before the label.
 */
data class HomeItem(
    val label: String,
    val action: HomeAction,
    val detail: String? = null,
    val checked: Boolean = false,
    val swatch: List<Int> = emptyList(),
    val kind: HomeRow = HomeRow.BUTTON,
    val logo: HomeLogo? = null,
)

/**
 * Touch mode's Home: the launcher menu's lists (`tools/bin/menu`'s
 * `menu_items`), from the same files, and what each item does. What runs a
 * program goes through `menu --act`, so both views run the same thing.
 * The main list leaves out Exit: closing the menu's tab means nothing here.
 * [servicesActive] is how many background services run and [services] is
 * the list as it was when this was made, so a change needs a new one
 * (the snapshot is what lets it leave the main thread, unlike [Services]).
 * Reads files only: any thread may use it.
 */
class HomeMenus(
    private val apps: WebApps,
    private val servicesActive: Int = 0,
    private val services: List<HomeService> = emptyList(),
    facts: () -> SystemFacts = { readSystemFacts(File(apps.rootfs)) },
    now: () -> Long = System::currentTimeMillis,
    /** The link to another phone, while there is one. */
    private val screen: ScreenHome? = null,
    /** Settings' pairing (Second screen), as it is now. */
    private val pairing: ScreenPairingShown? = null,
) {
    private val guestHome get() = apps.guestHome
    private val settings = HomeSettings(apps, facts, now)

    /** The list called [menu] ([HOME_MAIN], or a [HomeAction.Menu]'s name); empty if there's none. */
    fun items(menu: String): List<HomeItem> = when (menu) {
        HOME_MAIN -> main()
        "apps" -> webApps()
        "shortcuts" -> byLabel(apps.list()).map { HomeItem(it.label, act("shortcut:${it.name}")) }
        "terminal-apps" -> terminalApps()
        "games" -> games()
        "agents" -> AGENTS.map { (name, title) ->
            when {
                !installed(name) -> HomeItem("$title (install)", act("agent:$name"))
                name == CHAT_AGENT -> HomeItem(title, HomeAction.Chat(name))
                else -> HomeItem(title, act("agent:$name"))
            }
        }
        "system" -> listOf(HomeItem("Update all", act("update")), HomeItem("System info", HomeAction.Menu("info"))) +
            (if (gitHubReady()) listOf(HomeItem("GitHub setup", act("github"))) else emptyList()) +
            HomeItem("Undo", HomeAction.Menu("undo")) + settings.group("system")
        "services" -> serviceRows()
        SCREEN_SEND_MENU -> screenSend()
        "settings:screen" -> pairing?.let { shown ->
            screenPairingItems(shown, menu).orEmpty() + HomeItem("Settings", HomeAction.None, kind = HomeRow.SECTION) +
                settings.items(menu).orEmpty()
        } ?: settings.items(menu).orEmpty()
        else -> pairing?.let { screenPairingItems(it, menu) } ?: settings.items(menu)
            ?: if (menu.startsWith(SERVICE_MENU)) serviceItems(menu.removePrefix(SERVICE_MENU)) else emptyList()
    }

    private fun act(action: String) = menuActTab(action)

    private fun serviceRows(): List<HomeItem> =
        services.map { HomeItem("${it.name}${if (it.saved) "" else "*"} ${it.state}", HomeAction.Menu(SERVICE_MENU + it.name)) }
            .ifEmpty { listOf(HomeItem("(no services yet)", act("svchelp"))) }

    private fun serviceItems(name: String): List<HomeItem> {
        val service = services.find { it.name == name }
            ?: return listOf(HomeItem("(no service named $name)", HomeAction.None))
        fun item(label: String, op: ServiceOp) = HomeItem(label, HomeAction.Service(name, op))
        val running = service.state == ServiceState.RUNNING.word || service.state == ServiceState.STOPPING.word
        return listOfNotNull(
            item("Open", ServiceOp.OPEN),
            if (running) item("Stop", ServiceOp.STOP) else item("Start", ServiceOp.START),
            item("Restart", ServiceOp.RESTART),
            HomeItem("Log", act("svclog:$name")),
            when {
                !service.saved -> null
                service.autostart -> item("Autostart: on", ServiceOp.AUTOSTART_OFF)
                else -> item("Autostart: off", ServiceOp.AUTOSTART_ON)
            },
        )
    }

    private fun mainEntries(): List<Pair<String, String>> {
        for (guest in listOf("$guestHome/.config/mynx/menu.conf", "$TOOLS_MOUNT/menu.conf")) {
            val text = apps.host(guest)?.takeIf { it.isFile }?.let { runCatching { it.readText() }.getOrNull() } ?: continue
            parseMenuFile(text).takeIf { it.isNotEmpty() }?.let { return it }
        }
        return BUILT_IN_MENU
    }

    private fun main(): List<HomeItem> {
        val entries = mainEntries()
        val items = entries.mapNotNull { (label, action) -> item(label, action) }.toMutableList()
        if (!gitHubReady()) {
            val agents = items.indexOfFirst { it.action == HomeAction.Menu("agents") }
            items.add(if (agents >= 0) agents + 1 else items.size, HomeItem("Set up GitHub", act("github")))
        }
        val notice = File(apps.rootfs, UPDATE_NOTICE)
        if (notice.isFile && notice.length() > 0) items.add(0, HomeItem("Update available", act("appupdate")))
        return screenTop() + items
    }

    // First on Home while linked: sending (on the host), or what the host sent (on the screen).
    private fun screenTop(): List<HomeItem> {
        val link = screen ?: return emptyList()
        return when (link.role) {
            ScreenRole.HOST -> listOf(HomeItem("Send to ${link.peer}", HomeAction.Menu(SCREEN_SEND_MENU)))
            ScreenRole.SCREEN -> link.shown.map { HomeItem(it.title, HomeAction.ScreenShow(it.id), detail = "from ${link.peer}") }
        }
    }

    private fun screenSend(): List<HomeItem> {
        val link = screen ?: return listOf(HomeItem("(no screen is linked)", HomeAction.None))
        val desktop = if (link.desktop) {
            listOf(
                HomeItem("Send the desktop", HomeAction.None, kind = HomeRow.SECTION),
                HomeItem("Linux desktop", HomeAction.Config("screen-send", listOf("desktop"), back = true), logo = HomeLogo.Desktop),
            )
        } else {
            emptyList()
        }
        val apps = webApps().filter { it.action is HomeAction.App }.map { item ->
            item.copy(action = HomeAction.Config("screen-send", listOf("app", (item.action as HomeAction.App).name), back = true))
        }.ifEmpty { listOf(HomeItem("(no apps yet)", HomeAction.None)) }
        fun sendTab(which: String) = HomeAction.Config("screen-send", listOf("tab", which), back = true)
        val terminals = listOf(
            HomeItem("Send a terminal", HomeAction.None, kind = HomeRow.SECTION),
            HomeItem("New terminal", sendTab("new"), logo = HomeLogo.Terminal),
        ) + link.tabs.mapIndexed { i, title -> HomeItem(title, sendTab("${i + 1}"), detail = "tab ${i + 1}", logo = HomeLogo.Terminal) }
        val sent = if (link.sent.isEmpty()) emptyList() else {
            listOf(HomeItem("On ${link.peer}", HomeAction.None, kind = HomeRow.SECTION)) +
                link.sent.map { HomeItem("Take back ${it.title}", HomeAction.Config("screen-take", listOf("${it.id}"), back = true)) }
        }
        return sent + desktop + terminals + HomeItem("Send an app", HomeAction.None, kind = HomeRow.SECTION) + apps
    }

    private fun item(label: String, action: String): HomeItem? = when (action) {
        "shell" -> HomeItem(label, HomeAction.Shell)
        "exit", "touch-view" -> null // Home is touch view already
        "services" -> HomeItem(
            if (servicesActive > 0) "$label ● $servicesActive" else label,
            HomeAction.Menu("services"),
        )
        "apps", "terminal-apps", "games", "settings", "agents", "system", "help" -> HomeItem(label, HomeAction.Menu(action))
        "app-settings" -> HomeItem(label, HomeAction.Menu("settings"))
        "welcome" -> HomeItem(label, HomeAction.Menu("welcome"))
        "files" -> HomeItem(label, HomeAction.Files(guestHome))
        "desktop" -> HomeItem(label, HomeAction.Desktop, logo = HomeLogo.Desktop)
        else -> HomeItem(label, act("cmd:" + action.removePrefix("run ")))
    }

    private val colors by lazy { loadColorScheme(File(apps.home, "$CONFIG_DIR/colors.properties")).scheme }

    private fun byLabel(list: List<WebApp>) = list.sortedWith(compareBy({ it.label.uppercase() }, { it.label }))

    private fun webApps(): List<HomeItem> {
        val found = byLabel(apps.list()).map { app ->
            val logo = HomeLogo.Tile(appShortcut(app, app.icon?.let(apps::host), colors))
            HomeItem(app.label, HomeAction.App(app.name), logo = logo)
        }
        val items = found.ifEmpty { listOf(HomeItem("(no apps yet)", HomeAction.None)) }
        val terminalApps = mainEntries().none { it.second == "terminal-apps" }
        val folder = HomeItem("Terminal apps", HomeAction.Menu("terminal-apps"), logo = HomeLogo.Terminal)
        return items +
            (if (terminalApps) listOf(folder) else emptyList()) +
            (if (found.isEmpty()) emptyList() else listOf(HomeItem("Add to home screen…", HomeAction.Menu("shortcuts"))))
    }

    private fun programs(folder: String): List<Pair<String, File>> {
        val names = apps.host(folder)?.list()?.sorted() ?: return emptyList()
        return names.mapNotNull { name ->
            val guest = "$folder/$name"
            val file = apps.resolve(guest)?.let(apps::host) ?: return@mapNotNull null
            if (file.isFile && isExecutable(file)) guest to file else null
        }
    }

    private fun terminalApps(): List<HomeItem> {
        val found = listOf("$TOOLS_MOUNT/terminal-apps", "$guestHome/terminal-apps", "$guestHome/apps")
            .flatMap(::programs)
            .map { (guest, file) -> HomeItem(terminalAppLabel(guest, file), act("app:$guest")) }
            .sortedWith(compareBy({ it.label.uppercase() }, { it.label }))
        // nnn, the terminal's file manager, now that Home's Files is touch mode's own.
        return listOf(HomeItem("Files (nnn)", act("files"))) +
            found.ifEmpty { listOf(HomeItem("(no terminal apps yet)", HomeAction.None)) }
    }

    private fun games(): List<HomeItem> {
        val found = GAME_DIRS.map { if (it.startsWith("/")) it else "$guestHome/$it" }
            .flatMap(::programs)
            .map { (guest, _) ->
                val label = gameLabel(guest)
                val name = guest.substringAfterLast('/').let { if ('.' in it) it.substringBeforeLast('.') else it }
                val logo = gameLogo(name, label, gamePicture(guest.substringBeforeLast('/'), name), colors)
                HomeItem(label, act("game:$guest"), logo = HomeLogo.Tile(logo))
            }
        return found.ifEmpty { listOf(HomeItem("(no games yet)", HomeAction.None)) }
    }

    // A picture beside the game with its name: neon-flap.png for neon-flap.py.
    private fun gamePicture(folder: String, name: String): File? = GAME_PICTURES.firstNotNullOfOrNull { ending ->
        apps.resolve("$folder/$name.$ending")?.let(apps::host)?.takeIf { it.isFile }
    }

    private fun installed(command: String) = agentBinary(apps, command) != null

    private fun gitHubReady(): Boolean {
        val hosts = apps.host("$guestHome/.config/gh/hosts.yml") ?: return false
        val config = apps.host("$guestHome/.gitconfig")?.takeIf { it.isFile } ?: return false
        return hosts.length() > 0 && gitEmailSet(runCatching { config.readText() }.getOrDefault(""))
    }
}

/** A tab running the launcher menu's [action] (`menu --act`), so both views run the same code. */
fun menuActTab(action: String): HomeAction.Tab = HomeAction.Tab(runThenShell("keybar menu menu --act " + shellQuote(action)))

// By the mode bits: on Android, canExecute() asks the kernel, which
// refuses every file in an app's data.
internal fun isExecutable(file: File) = runCatching {
    Files.getPosixFilePermissions(file.toPath()).any { it in EXECUTE_BITS }
}.getOrDefault(false)

/** A terminal app's label as the menu gives it: its `# label:` line, else its file's name. */
internal fun terminalAppLabel(guest: String, file: File): String {
    val head = ByteArray(LABEL_BYTES)
    val size = runCatching { file.inputStream().use { it.read(head) } }.getOrDefault(0).coerceAtLeast(0)
    return head.decodeToString(0, size).lineSequence().take(LABEL_LINES)
        .firstNotNullOfOrNull { LABEL_LINE.find(it)?.groupValues?.get(1) }
        ?.take(LABEL_MAX) ?: gameLabel(guest)
}

/** `~/.gitconfig` has `email` in its `[user]` section. */
private fun gitEmailSet(config: String): Boolean {
    var inUser = false
    for (raw in config.lines()) {
        val line = raw.trim()
        if (line.startsWith("[")) inUser = line.lowercase() == "[user]"
        else if (inUser && line.lowercase().substringBefore('=').trim() == "email" && line.substringAfter('=', "").isNotBlank()) return true
    }
    return false
}

/** As the launcher menu names a game after its file: `neon-flap.py` → "Neon Flap". */
private fun gameLabel(path: String): String =
    path.substringAfterLast('/').split('-', '_', '.')
        .filter { it.isNotEmpty() && it != "py" && it != "sh" }
        .joinToString(" ") { w -> w.replaceFirstChar { it.uppercase() } }
        .take(LABEL_MAX)

/** The items of a `menu.conf`, as (label, action); lines the launcher menu would refuse are left out. */
private fun parseMenuFile(text: String): List<Pair<String, String>> = text.lines().mapNotNull { raw ->
    val line = raw.trim()
    if (line.isEmpty() || line.startsWith("#") || '=' !in line) return@mapNotNull null
    val label = line.substringBefore('=').trim().take(LABEL_MAX)
    val action = line.substringAfter('=').trim()
    val known = action in MENU_ACTIONS || (action.startsWith("run ") && action.length > 4)
    if (label.isEmpty() || !known) null else label to action
}

private val MENU_ACTIONS = setOf(
    "shell", "files", "apps", "terminal-apps", "games", "settings", "app-settings", "agents", "services",
    "system", "help", "welcome", "touch-view", "desktop", "exit",
)
