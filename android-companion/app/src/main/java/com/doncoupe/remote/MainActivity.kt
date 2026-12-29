package com.doncoupe.remote

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException

class MainActivity : Activity() {
    private lateinit var prefs: SharedPreferences
    private lateinit var status: TextView
    private var busy = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        prefs = getSharedPreferences("doncoupe", MODE_PRIVATE)
        status = findViewById(R.id.statusText)

        findViewById<Button>(R.id.scanButton).setOnClickListener { requestScan() }
        findViewById<Button>(R.id.findButton).setOnClickListener { discover() }

        val host = findViewById<EditText>(R.id.hostEdit)
        val port = findViewById<EditText>(R.id.portEdit)
        val token = findViewById<EditText>(R.id.tokenEdit)
        host.setText(prefs.getString("host", ""))
        port.setText(prefs.getInt("port", 8080).toString())
        token.setText(prefs.getString("token", ""))

        findViewById<Button>(R.id.connectButton).setOnClickListener {
            val h = host.text.toString().trim()
            val p = port.text.toString().trim().toIntOrNull() ?: 8080
            val t = token.text.toString().trim()
            if (h.isEmpty() || t.isEmpty()) {
                Toast.makeText(this, "Enter the PC address and the pair token", Toast.LENGTH_SHORT).show()
            } else {
                connectTo(h, p, t)
            }
        }
    }

    private fun requestScan() {
        if (Build.VERSION.SDK_INT >= 23 &&
            checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), 11)
        } else {
            startScanner()
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 11) {
            if (grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                startScanner()
            } else {
                Toast.makeText(this, "Camera permission is needed to scan the QR code", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun startScanner() {
        startActivityForResult(Intent(this, QrScannerActivity::class.java), 21)
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 21 && resultCode == RESULT_OK && data != null) {
            val payload = data.getStringExtra("payload") ?: return
            try {
                val obj = JSONObject(payload)
                val h = obj.optString("h", "")
                val p = obj.optInt("p", 8080)
                val t = obj.optString("t", "")
                if (h.isEmpty() || t.isEmpty()) {
                    status.text = "This QR code is not a Don Coupé pairing code."
                } else {
                    connectTo(h, p, t)
                }
            } catch (e: Exception) {
                status.text = "This QR code is not a Don Coupé pairing code."
            }
        }
    }

    private fun connectTo(host: String, port: Int, token: String) {
        prefs.edit().putString("host", host).putInt("port", port).putString("token", token).apply()
        val i = Intent(this, DeckActivity::class.java)
        i.putExtra("host", host)
        i.putExtra("port", port)
        i.putExtra("token", token)
        startActivity(i)
    }

    private fun discover() {
        if (busy) return
        busy = true
        status.text = "Searching for Don Coupé Studios on this Wi-Fi…"
        Thread {
            var result: JSONObject? = null
            var sock: DatagramSocket? = null
            try {
                sock = DatagramSocket()
                sock.broadcast = true
                sock.soTimeout = 1000
                val msg = "DCS_DISCOVER".toByteArray(Charsets.UTF_8)
                val addr = InetAddress.getByName("255.255.255.255")
                val packet = DatagramPacket(msg, msg.size, addr, 8089)
                val end = System.currentTimeMillis() + 3500
                while (System.currentTimeMillis() < end && result == null) {
                    try {
                        sock.send(packet)
                    } catch (e: Exception) {
                        // broadcast may be blocked on some networks; keep trying
                    }
                    val buf = ByteArray(2048)
                    val reply = DatagramPacket(buf, buf.size)
                    try {
                        sock.receive(reply)
                        val text = String(reply.data, 0, reply.length, Charsets.UTF_8)
                        val obj = JSONObject(text)
                        val h = obj.optString("h", reply.address.hostAddress ?: "")
                        val t = obj.optString("t", "")
                        if ((obj.optString("type") == "dcs-here" || obj.has("t")) && h.isNotEmpty() && t.isNotEmpty()) {
                            result = obj
                        }
                    } catch (e: SocketTimeoutException) {
                        // try again until the timeout ends
                    } catch (e: Exception) {
                        // ignore garbage packets
                    }
                }
            } catch (e: Exception) {
                // network error: reported below
            } finally {
                try {
                    sock?.close()
                } catch (e: Exception) {
                }
            }
            val found = result
            runOnUiThread {
                busy = false
                if (found == null) {
                    status.text = "No PC found. Check Wi-Fi and the PC app, or scan the QR code."
                } else {
                    val h = found.optString("h")
                    val p = found.optInt("p", 8080)
                    val t = found.optString("t")
                    status.text = "Found " + found.optString("n", h) + " at " + h + ":" + p
                    connectTo(h, p, t)
                }
            }
        }.start()
    }
}
