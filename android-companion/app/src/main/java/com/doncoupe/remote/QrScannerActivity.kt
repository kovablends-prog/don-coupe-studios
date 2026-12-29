package com.doncoupe.remote

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.hardware.Camera
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import java.util.EnumMap

/**
 * QR scanner for the pairing code.  Uses the classic android.hardware.Camera API
 * (no AndroidX, no Google Play services) and the zxing core decoder.
 */
@Suppress("DEPRECATION")
class QrScannerActivity : Activity(), SurfaceHolder.Callback, Camera.PreviewCallback {
    private var camera: Camera? = null
    private var workerThread: HandlerThread? = null
    private var worker: Handler? = null
    private val reader = MultiFormatReader()
    private var busy = false
    private var done = false
    private var previewW = 0
    private var previewH = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val root = FrameLayout(this)
        val surfaceView = SurfaceView(this)
        surfaceView.holder.addCallback(this)
        root.addView(
            surfaceView,
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        )

        val hint = TextView(this)
        hint.text = "Point the phone at the QR code in the PC app"
        hint.setTextColor(Color.WHITE)
        hint.textSize = 16f
        hint.setPadding(28, 56, 28, 56)
        hint.setBackgroundColor(0x99000000.toInt())
        root.addView(
            hint,
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        )
        setContentView(root)

        val hints = EnumMap<DecodeHintType, Any>(DecodeHintType::class.java)
        hints[DecodeHintType.TRY_HARDER] = java.lang.Boolean.TRUE
        hints[DecodeHintType.POSSIBLE_FORMATS] = listOf(BarcodeFormat.QR_CODE)
        reader.setHints(hints)

        val thread = HandlerThread("qr-decode")
        thread.start()
        workerThread = thread
        worker = Handler(thread.looper)
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        startCamera(holder)
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        stopCamera()
    }

    private fun startCamera(holder: SurfaceHolder) {
        stopCamera()
        try {
            val cam = Camera.open() ?: return
            camera = cam
            val params = cam.parameters
            val sizes = params.supportedPreviewSizes
            var best = sizes[0]
            for (s in sizes) {
                if (s.width * s.height > best.width * best.height && s.width <= 1280) {
                    best = s
                }
            }
            params.setPreviewSize(best.width, best.height)
            val focusModes = params.supportedFocusModes
            if (focusModes != null && focusModes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)) {
                params.focusMode = Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE
            }
            cam.parameters = params
            previewW = best.width
            previewH = best.height
            cam.setDisplayOrientation(90)
            cam.setPreviewDisplay(holder)
            cam.setPreviewCallback(this)
            cam.startPreview()
        } catch (e: Exception) {
            finish()
        }
    }

    private fun stopCamera() {
        val cam = camera ?: return
        camera = null
        try {
            cam.setPreviewCallback(null)
            cam.stopPreview()
            cam.release()
        } catch (e: Exception) {
        }
    }

    override fun onPreviewFrame(data: ByteArray?, cam: Camera?) {
        if (data == null || done || busy) return
        val handler = worker ?: return
        busy = true
        val w = previewW
        val h = previewH
        handler.post {
            try {
                if (!done) {
                    val source = PlanarYUVLuminanceSource(data, w, h, 0, 0, w, h, false)
                    val bitmap = BinaryBitmap(HybridBinarizer(source))
                    try {
                        val result = reader.decodeWithState(bitmap)
                        val text = result.text
                        if (text != null && text.isNotEmpty()) {
                            done = true
                            runOnUiThread {
                                setResult(RESULT_OK, Intent().putExtra("payload", text))
                                finish()
                            }
                        }
                    } catch (e: Exception) {
                        // no QR code in this frame yet
                    } finally {
                        reader.reset()
                    }
                }
            } finally {
                busy = false
            }
        }
    }

    override fun onDestroy() {
        stopCamera()
        workerThread?.quitSafely()
        super.onDestroy()
    }
}
