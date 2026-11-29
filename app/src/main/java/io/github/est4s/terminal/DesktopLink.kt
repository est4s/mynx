package io.github.est4s.terminal

import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Parcel
import android.os.ParcelFileDescriptor
import android.view.Surface
import io.github.est4s.terminal.core.DesktopClipboard
import io.github.est4s.terminal.core.DesktopOther
import io.github.est4s.terminal.core.DesktopPointer
import io.github.est4s.terminal.core.DesktopScreens
import io.github.est4s.terminal.core.DesktopSurface
import io.github.est4s.terminal.core.PixelRect
import io.github.est4s.terminal.core.ScreenAlignment
import io.github.est4s.terminal.core.ScreenDesktopMode
import io.github.est4s.terminal.core.ScreenSide
import io.github.est4s.terminal.core.DesktopSurfaceUse
import io.github.est4s.terminal.core.X11Events
import io.github.est4s.terminal.core.X11Input
import io.github.est4s.terminal.core.X11ServerEvent
import io.github.est4s.terminal.core.X11_GET_X_CONNECTION
import io.github.est4s.terminal.core.X11_INTERFACE
import io.github.est4s.terminal.core.X11_SECOND_WINDOW_CHANGED
import io.github.est4s.terminal.core.X11_START_ACTION
import io.github.est4s.terminal.core.X11_WINDOW_CHANGED
import io.github.est4s.terminal.core.desktopScale
import java.io.FileInputStream
import java.io.FileOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.concurrent.thread

private const val LOG_LINES = 200

/** What the desktop's view needs from the X server: [DesktopLink], or a stand-in for the screenshots. */
interface DesktopScreenLink {
    /** Whether the X server has taken our connection, so it's running and gets what's sent. */
    val connected: Boolean

    /** Called on the main thread when [connected] changes or [log] grows. */
    var listener: (() -> Unit)?

    /** What happened, newest last: connections, failures. */
    fun log(): String

    fun send(events: List<X11Input>)

    /** The view's [surface], [width] × [height] X pixels at [framerate]; [fresh]: a new one (created since the last call). */
    fun surface(surface: Surface, width: Int, height: Int, framerate: Int, fresh: Boolean)

    /** The view's surface is going: the server must stop drawing into it first. */
    fun surfaceGone()

    /** The view must get a new SurfaceView ([newSurfaceView]) before the connected server can draw: core's DesktopSurfaceUse. */
    val wantsNewSurface: Boolean get() = false

    /** The view has a new SurfaceView: its old surface is no more. */
    fun newSurfaceView() {}

    /** Android's clipboard as text (null: none, or not readable), read while the desktop shows. */
    fun androidClipboard(text: String?)

    /** The X server's one pointer, shared with the other phone's gestures (the extended screen); null: the view's own. */
    val pointer: DesktopPointer? get() = null

    /** This phone's part of the X screen, once the view gave its size; null: all of it. */
    val hostMonitor: PixelRect? get() = null

    /** The view's screen area is [width] x [height] pixels (without the soft keyboard): the layout follows. */
    fun view(width: Int, height: Int) {}

    /** Where the view's surface goes in that area (its pixels) while the other phone has a part; null: all of it. */
    val hostSurface: PixelRect? get() = null

    /** [watcher] hears the pointer move from elsewhere (the other phone), and the monitors change; null stops. */
    fun watch(watcher: (() -> Unit)?) {}
}

/**
 * mynx's side of Termux:X11's X server (the facts of its interface are
 * core's X11Input.kt). The server, a process of its own, broadcasts its
 * binder to this app every second until a connection is taken; we take
 * it as soon as it comes, whatever the view is doing, so a server that
 * was running when the app came back is found again. Through the binder
 * the view's surface is handed over (`windowChanged`); through the socket
 * it gives (`getXConnection`) the input is written, and what the server
 * sends back is read: X's clipboard goes to Android's, and a paste in X
 * of what Android had is answered (core's DesktopClipboard); the rest
 * (heartbeats, its state) is dropped. Lives in the service; main thread.
 */
class DesktopLink(private val context: Context, private val main: Handler) : DesktopScreenLink {
    override var listener: (() -> Unit)? = null
    private val lines = ArrayDeque<String>()
    private var receiver: BroadcastReceiver? = null
    private var server: IBinder? = null
    private var connection: ParcelFileDescriptor? = null
    private var events: FileOutputStream? = null
    private var surface: Surface? = null
    private var width = 0
    private var height = 0
    private var framerate = 0
    private val screen = DesktopSurface()
    private val use = DesktopSurfaceUse()
    private val clipboard = DesktopClipboard()
    // The other phone's surface (an encoder's input), while the desktop is sent there.
    private var second: Surface? = null
    private var hostKnown = false
    private var watcher: (() -> Unit)? = null

    /** Where the desktop is on each phone (the extended screen); [other] changes it. */
    val screens = DesktopScreens()

    override val pointer = DesktopPointer().apply { listener = { pointerMoved() } }

    /** The other phone's side hears the pointer and the monitors change: [DesktopCaster]. */
    var otherWatcher: (() -> Unit)? = null

    /** Called when a connection to the X server ends (it stopped). */
    var onGone: (() -> Unit)? = null

    /** A new X server can't draw into the other phone's surface an earlier one drew into: [DesktopCaster] makes a new one. */
    var onSecondStale: (() -> Unit)? = null
    private val secondUse = DesktopSurfaceUse()

    override val hostMonitor: PixelRect? get() = if (hostKnown) screens.hostRect else null

    override val hostSurface: PixelRect? get() = screens.hostSurface

    // An X pixel's size here: the view's density's, at this phone's real dpi.
    private fun viewOf(width: Int, height: Int): Boolean {
        val metrics = context.resources.displayMetrics
        hostKnown = true
        return screens.view(width, height, metrics.xdpi, metrics.ydpi, desktopScale(metrics.density))
    }

    override fun view(width: Int, height: Int) {
        if (width <= 0 || height <= 0) return
        if (!viewOf(width, height)) return
        if (screens.monitors != null) {
            note(layoutLine())
            sendLayout()
        }
        monitorsChanged()
    }

    /** The pair's alignment (the extended screen) is [to]: the other phone's part moves at once. */
    fun align(to: ScreenAlignment) {
        if (!screens.align(to)) return
        if (screens.monitors != null) sendLayout()
        monitorsChanged()
    }

    private fun layoutLine(): String = screens.fit?.let {
        "the desktop's monitors: this phone ${it.monitors.host} (its surface ${it.hostSurface} of its view), " +
            "the other ${it.monitors.screen} (${it.monitors.mode.word}, its picture ${it.picture} of its video)"
    } ?: "the desktop is this phone's alone"

    override fun watch(watcher: (() -> Unit)?) {
        this.watcher = watcher
    }

    private fun pointerMoved() {
        watcher?.invoke()
        otherWatcher?.invoke()
    }

    override val connected: Boolean get() = events != null

    override fun log(): String = lines.joinToString("\n")

    fun note(line: String) {
        val time = SimpleDateFormat("HH:mm:ss", Locale.ROOT).format(Date())
        lines.addLast("$time $line")
        while (lines.size > LOG_LINES) lines.removeFirst()
        listener?.invoke()
    }

    /** Listens for the server's broadcast; until [stop]. */
    fun start() {
        if (receiver != null) return
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context, intent: Intent) {
                val binder = intent.getBundleExtra(null)?.getBinder(null)
                if (binder == null) {
                    note("a start broadcast without the server's binder")
                    return
                }
                if (binder == server && connected) return
                connect(binder)
            }
        }
        // Only this app's own processes (the X server runs as its uid) can reach it.
        val filter = IntentFilter(X11_START_ACTION)
        if (Build.VERSION.SDK_INT >= 33) {
            context.registerReceiver(r, filter, null, main, Context.RECEIVER_NOT_EXPORTED)
        } else {
            context.registerReceiver(r, filter, null, main)
        }
        receiver = r
    }

    fun stop() {
        receiver?.let { runCatching { context.unregisterReceiver(it) } }
        receiver = null
        disconnect()
    }

    private fun connect(binder: IBinder) {
        disconnect()
        try {
            server = binder
            binder.linkToDeath({ main.post { if (server === binder) gone("the X server stopped") } }, 0)
            val pfd = call(binder, X11_GET_X_CONNECTION, {}) { reply ->
                if (reply.readInt() != 0) ParcelFileDescriptor.CREATOR.createFromParcel(reply) else null
            }
            if (pfd == null) {
                server = null
                note("the X server gave no connection")
                return
            }
            connection = pfd
            events = FileOutputStream(pfd.fileDescriptor)
            read(binder, pfd)
            screen.reconnected()
            use.connected()
            send(clipboard.connected())
            note("connected to the X server")
            surface?.let { if (use.mayHandOver()) handOver(it, fresh = true) }
            // A server from before (or restarted) knows nothing of the other phone's part, or still has it.
            if (hostKnown) sendLayout()
            secondUse.connected()
            second?.let {
                if (secondUse.mayHandOver()) {
                    windowChanged(it, X11_SECOND_WINDOW_CHANGED)
                    secondUse.handedOver()
                } else {
                    note("the other phone's surface was the old X server's: a new one")
                    onSecondStale?.invoke()
                }
            }
        } catch (e: Exception) {
            disconnect()
            note("connecting to the X server failed: ${e.stackTraceToString()}")
        }
    }

    // Always read: unread, the socket would fill and the server would block writing to it.
    // The stream isn't closed: the descriptor is the ParcelFileDescriptor's.
    private fun read(binder: IBinder, pfd: ParcelFileDescriptor) {
        thread(name = "x11-events", isDaemon = true) {
            val events = X11Events(FileInputStream(pfd.fileDescriptor))
            runCatching {
                while (true) {
                    val event = events.next() ?: break
                    if (event is X11ServerEvent.Other) continue
                    main.post { if (server === binder) serverSent(event) }
                }
            }
            main.post { if (server === binder) gone("the X server closed the connection") }
        }
    }

    private fun serverSent(event: X11ServerEvent) {
        when (event) {
            is X11ServerEvent.Clipboard -> clipboard.fromX(event.text)?.let { text ->
                runCatching {
                    context.getSystemService(ClipboardManager::class.java)
                        .setPrimaryClip(ClipData.newPlainText("desktop", text))
                }.onFailure { note("copying X's clipboard to Android's failed: $it") }
            }
            is X11ServerEvent.ClipboardTooBig -> note("X's clipboard (${event.bytes} bytes) is too big for Android's")
            X11ServerEvent.ClipboardRequest -> send(clipboard.request())
            is X11ServerEvent.MonitorsShown -> {
                screens.shown(event)
                monitorsChanged()
            }
            is X11ServerEvent.Other -> Unit
        }
    }

    override fun androidClipboard(text: String?) {
        if (connected) send(clipboard.fromAndroid(text))
    }

    private fun gone(why: String) {
        disconnect()
        note(why)
    }

    private fun disconnect() {
        val wasConnected = connected
        runCatching { connection?.close() }
        connection = null
        events = null
        server = null
        if (wasConnected) {
            listener?.invoke()
            onGone?.invoke()
        }
    }

    private fun <T> call(binder: IBinder, code: Int, write: (Parcel) -> Unit, read: (Parcel) -> T): T {
        val data = Parcel.obtain()
        val reply = Parcel.obtain()
        try {
            data.writeInterfaceToken(X11_INTERFACE)
            write(data)
            binder.transact(code, data, reply, 0)
            reply.readException()
            return read(reply)
        } finally {
            data.recycle()
            reply.recycle()
        }
    }

    // The server waits until its renderer has let go of the old surface, so this returns after.
    private fun windowChanged(s: Surface?, code: Int = X11_WINDOW_CHANGED) {
        val binder = server ?: return
        try {
            call(binder, code, { data ->
                if (s != null) {
                    data.writeInt(1)
                    s.writeToParcel(data, 0)
                } else {
                    data.writeInt(0)
                }
            }) {}
        } catch (e: Exception) {
            note("handing the screen to the X server failed: $e")
        }
    }

    override fun surface(surface: Surface, width: Int, height: Int, framerate: Int, fresh: Boolean) {
        this.surface = surface
        this.width = width
        this.height = height
        this.framerate = framerate
        // The layout follows the view's area (view()), which the surface's size comes from.
        if (!connected) return
        if (use.mayHandOver()) handOver(surface, fresh) else listener?.invoke()
    }

    private fun handOver(s: Surface, fresh: Boolean) {
        windowChanged(s)
        use.handedOver()
        send(screen.handover(width, height, framerate, fresh))
    }

    /**
     * The other phone's part of the desktop ([to], null: none), on its
     * [side], as [mode] says; laid out at once. Before this phone's view
     * ever gave its size, its monitor is the phone's whole screen.
     */
    fun other(to: DesktopOther?, side: ScreenSide, mode: ScreenDesktopMode) {
        if (!hostKnown && to != null) {
            val metrics = context.resources.displayMetrics
            viewOf(metrics.widthPixels, metrics.heightPixels)
        }
        if (!screens.other(to, side, mode)) return
        note("${layoutLine()}, ${side.word}")
        sendLayout()
        monitorsChanged()
    }

    private fun sendLayout() {
        if (connected) send(listOf(screens.event()))
    }

    // The monitors moved: the pointer is kept on them, and both phones' gestures follow.
    private fun monitorsChanged() {
        pointer.areas = screens.areas
        watcher?.invoke()
        otherWatcher?.invoke()
    }

    /** The other phone's [surface] (its encoder's input), for the X server to draw its part into; null takes it away. */
    fun secondSurface(surface: Surface?) {
        if (surface === second) return
        second = surface
        // Each surface given here is a new one (a new bridge or encoder).
        secondUse.replaced()
        if (!connected) return note("the other phone's surface waits for the X server")
        windowChanged(surface, X11_SECOND_WINDOW_CHANGED)
        if (surface != null) secondUse.handedOver()
        note(if (surface != null) "the other phone's surface handed to the X server" else "the other phone's surface taken from the X server")
    }

    override val wantsNewSurface: Boolean get() = connected && !use.mayHandOver()

    override fun newSurfaceView() {
        surface = null
        use.replaced()
        note("a new surface for the new X server")
    }

    override fun surfaceGone() {
        surface = null
        if (connected) windowChanged(null)
    }

    override fun send(events: List<X11Input>) {
        val out = this.events ?: return
        try {
            for (e in events) out.write(e.encode())
        } catch (e: Exception) {
            gone("sending to the X server failed: $e")
        }
    }
}
