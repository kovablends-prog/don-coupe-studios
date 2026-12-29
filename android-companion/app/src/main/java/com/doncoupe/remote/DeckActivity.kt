package com.doncoupe.remote

import android.app.Activity
import android.app.AlertDialog
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Control deck: scene buttons, live window list, picture picker, Go Live / Stop,
 * mic + desktop mute (synced both ways), chat feed and telemetry.
 */
@Suppress("DEPRECATION")
class DeckActivity : Activity() {
    private lateinit var host: String
    private var port = 8080
    private lateinit var token: String
    private val client = OkHttpClient.Builder().pingInterval(15, TimeUnit.SECONDS).build()
    private val main = Handler(Looper.getMainLooper())
    private var ws: WebSocket? = null
    private var connected = false
    private var reconnectPending = false
    private var stopped = false
    private var state: JSONObject? = null
    private var updatingUi = false
    private var lastWindowsKey = ""

    private lateinit var statusText: TextView
    private lateinit var liveButton: Button
    private lateinit var sceneDesktop: Button
    private lateinit var sceneWindow: Button
    private lateinit var scenePicture: Button
    private lateinit var windowList: LinearLayout
    private lateinit var micSwitch: Switch
    private lateinit var desktopSwitch: Switch
    private lateinit var telemetryText: TextView
    private lateinit var chatText: TextView
    private lateinit var chatScroll: ScrollView
    private lateinit var errorText: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(R.layout.activity_deck)

        host = intent.getStringExtra("host") ?: ""
        port = intent.getIntExtra("port", 8080)
        token = intent.getStringExtra("token") ?: ""

        statusText = findViewById(R.id.connText)
        liveButton = findViewById(R.id.liveButton)
        sceneDesktop = findViewById(R.id.sceneDesktop)
        sceneWindow = findViewById(R.id.sceneWindow)
        scenePicture = findViewById(R.id.scenePicture)
        windowList = findViewById(R.id.windowList)
        micSwitch = findViewById(R.id.micSwitch)
        desktopSwitch = findViewById(R.id.desktopSwitch)
        telemetryText = findViewById(R.id.telemetryText)
        chatText = findViewById(R.id.chatText)
        chatScroll = findViewById(R.id.chatScroll)
        errorText = findViewById(R.id.errorText)

        sceneDesktop.setOnClickListener {
            send(JSONObject().put("type", "set_scene").put("scene", "desktop"))
        }
        sceneWindow.setOnClickListener {
            Toast.makeText(this, "Tap a window in the list below", Toast.LENGTH_SHORT).show()
        }
        scenePicture.setOnClickListener { choosePicture() }
        liveButton.setOnClickListener { confirmLive() }
        findViewById<Button>(R.id.refreshButton).setOnClickListener {
            send(JSONObject().put("type", "refresh"))
        }
        micSwitch.setOnCheckedChangeListener { _, checked ->
            if (!updatingUi) sendMute("mic", checked)
        }
        desktopSwitch.setOnCheckedChangeListener { _, checked ->
            if (!updatingUi) sendMute("desktop", checked)
        }
        connect()
    }

    override fun onDestroy() {
        stopped = true
        main.removeCallbacksAndMessages(null)
        try {
            ws?.close(1000, "bye")
        } catch (e: Exception) {
        }
        client.dispatcher.executorService.shutdown()
        super.onDestroy()
    }

    private fun connect() {
        if (stopped) return
        statusText.text = "Connecting to " + host + ":" + port + "…"
        val url = "ws://" + host + ":" + port + "/ws?token=" + token
        val request = Request.Builder().url(url).build()
        ws = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                connected = true
                main.post { statusText.text = "Connected to " + host + ":" + port }
                send(JSONObject().put("type", "refresh"))
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handleMessage(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                connectionLost()
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                connectionLost()
            }
        })
    }

    private fun connectionLost() {
        if (stopped) return
        val wasConnected = connected
        connected = false
        if (reconnectPending) return
        reconnectPending = true
        main.post {
            if (!stopped) {
                statusText.text = if (wasConnected) "Connection lost. Reconnecting…" else "Cannot connect. Retrying…"
                liveButton.isEnabled = false
            }
        }
        main.postDelayed({
            reconnectPending = false
            if (!stopped) connect()
        }, 2000)
    }

    private fun send(obj: JSONObject) {
        val socket = ws
        if (!connected || socket == null) {
            Toast.makeText(this, "Not connected", Toast.LENGTH_SHORT).show()
            return
        }
        val copy = JSONObject(obj.toString())
        copy.put("token", token)
        socket.send(copy.toString())
    }

    private fun sendMute(target: String, muted: Boolean) {
        send(JSONObject().put("type", "set_mute").put("target", target).put("muted", muted))
    }

    private fun handleMessage(text: String) {
        try {
            val obj = JSONObject(text)
            when (obj.optString("type")) {
                "state" -> {
                    val data = obj.optJSONObject("data")
                    if (data != null) main.post { applyState(data) }
                }
                "ack" -> {
                    if (!obj.optBoolean("ok", true)) {
                        val msg = obj.optString("error", "Command failed")
                        main.post { Toast.makeText(this, msg, Toast.LENGTH_SHORT).show() }
                    }
                }
            }
        } catch (e: Exception) {
            // ignore malformed messages
        }
    }

    private fun applyState(s: JSONObject) {
        if (stopped) return
        state = s
        updatingUi = true
        val live = s.optBoolean("live", false)
        statusText.text = if (live) "LIVE on " + host else "Connected to " + host + ":" + port + " (offline)"
        liveButton.isEnabled = true
        liveButton.text = if (live) "■ Stop Stream" else "● Go Live"
        liveButton.setBackgroundColor(if (live) 0xFFB03024.toInt() else 0xFF1F7A3D.toInt())

        val scene = s.optJSONObject("scene") ?: JSONObject()
        val stype = scene.optString("type", "desktop")
        sceneDesktop.alpha = if (stype == "desktop") 1f else 0.55f
        sceneWindow.alpha = if (stype == "window") 1f else 0.55f
        scenePicture.alpha = if (stype == "picture") 1f else 0.55f

        val audio = s.optJSONObject("audio") ?: JSONObject()
        micSwitch.isChecked = audio.optBoolean("mic_muted", false)
        desktopSwitch.isChecked = audio.optBoolean("desktop_muted", false)
        updatingUi = false

        rebuildWindows(s.optJSONArray("windows") ?: JSONArray(), scene.optString("window_id", ""))

        val status = s.optJSONObject("status") ?: JSONObject()
        val mode = if (s.optString("aspect") == "16:9") "16:9" else "9:16"
        val enc = s.optString("encoder", "")
        val text = StringBuilder()
        text.append("State: ").append(if (live) "LIVE" else "OFFLINE").append("\n")
        text.append("Uptime: ").append(fmtUptime(status.optInt("uptime", 0))).append("\n")
        text.append("Bitrate: ").append(status.optDouble("bitrate_kbps", 0.0).toInt())
            .append(" kbps (target ").append(s.optInt("bitrate_kbps", 0)).append(")\n")
        text.append("FPS: ").append(status.optDouble("fps", 0.0)).append("\n")
        text.append("PC RAM: ").append(String.format("%.0f", status.optDouble("ram_mb", 0.0))).append(" MB\n")
        text.append("Encoder: ").append(if (enc.isEmpty()) "—" else enc.uppercase()).append(" · ").append(mode)
            .append(" (").append(s.optInt("width", 0)).append("×").append(s.optInt("height", 0)).append(")")
        if (s.optBoolean("low_ram", false)) text.append("\nLow-RAM Mode: on")
        telemetryText.text = text.toString()

        errorText.text = s.optString("error", "")

        val chat = s.optJSONArray("chat") ?: JSONArray()
        val lines = ArrayList<String>()
        val startIdx = maxOf(0, chat.length() - 50)
        for (i in startIdx until chat.length()) {
            val m = chat.optJSONObject(i) ?: continue
            val tag = if (m.optString("platform") == "twitch") "TW" else "TT"
            lines.add("[" + tag + "] " + m.optString("user") + ": " + m.optString("text"))
        }
        chatText.text = if (lines.isEmpty()) "No chat messages yet." else lines.joinToString("\n")
        chatScroll.post { chatScroll.fullScroll(View.FOCUS_DOWN) }
    }

    private fun rebuildWindows(windows: JSONArray, currentId: String) {
        val key = windows.toString() + "|" + currentId
        if (key == lastWindowsKey) return
        lastWindowsKey = key
        windowList.removeAllViews()
        if (windows.length() == 0) {
            val tv = TextView(this)
            tv.text = "No windows found on the PC"
            tv.setTextColor(0xFF8A8A96.toInt())
            windowList.addView(tv)
            return
        }
        val count = minOf(windows.length(), 50)
        for (i in 0 until count) {
            val w = windows.optJSONObject(i) ?: continue
            val id = w.optString("id")
            val title = w.optString("title", id)
            val b = Button(this)
            b.text = (if (id == currentId) "● " else "") + title
            b.isAllCaps = false
            b.textSize = 13f
            b.setOnClickListener {
                send(JSONObject().put("type", "set_scene").put("scene", "window").put("window_id", id))
            }
            windowList.addView(b, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT))
        }
    }

    private fun choosePicture() {
        val s = state ?: return
        val pictures = s.optJSONArray("pictures") ?: JSONArray()
        if (pictures.length() == 0) {
            send(JSONObject().put("type", "set_scene").put("scene", "picture"))
            return
        }
        val names = ArrayList<String>()
        val paths = ArrayList<String>()
        val count = minOf(pictures.length(), 50)
        for (i in 0 until count) {
            val p = pictures.optJSONObject(i) ?: continue
            names.add(p.optString("name"))
            paths.add(p.optString("path"))
        }
        AlertDialog.Builder(this)
            .setTitle("Choose a picture scene")
            .setItems(names.toTypedArray()) { _, which ->
                if (which < paths.size) {
                    send(JSONObject().put("type", "set_scene").put("scene", "picture").put("picture", paths[which]))
                }
            }
            .show()
    }

    private fun confirmLive() {
        val live = state?.optBoolean("live", false) ?: false
        if (live) {
            AlertDialog.Builder(this)
                .setTitle("Stop stream")
                .setMessage("Stop the live stream on the PC?")
                .setPositiveButton("Stop") { _, _ -> send(JSONObject().put("type", "stop_stream")) }
                .setNegativeButton("Cancel", null)
                .show()
        } else {
            AlertDialog.Builder(this)
                .setTitle("Go live")
                .setMessage("Start the live stream on the PC now?")
                .setPositiveButton("Go Live") { _, _ -> send(JSONObject().put("type", "start_stream")) }
                .setNegativeButton("Cancel", null)
                .show()
        }
    }

    private fun fmtUptime(sec: Int): String {
        val s = maxOf(0, sec)
        return String.format("%02d:%02d:%02d", s / 3600, (s % 3600) / 60, s % 60)
    }
}
