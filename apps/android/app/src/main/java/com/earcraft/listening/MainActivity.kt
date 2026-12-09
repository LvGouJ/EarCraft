package com.earcraft.listening

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import java.io.ByteArrayInputStream
import java.io.FilterInputStream
import java.io.IOException
import java.io.InputStream
import java.util.Locale

class MainActivity : ComponentActivity() {
    private lateinit var web: WebView
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pendingExport: String? = null

    private val openDocument = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val callback = fileCallback
        fileCallback = null
        callback?.onReceiveValue(uri?.let { arrayOf(it) })
    }

    private val saveDocument = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val content = pendingExport
        pendingExport = null
        val uri = result.data?.data
        if (result.resultCode == Activity.RESULT_OK && uri != null && content != null) {
            try {
                val stream = contentResolver.openOutputStream(uri, "wt") ?: throw IOException("Missing output stream")
                stream.bufferedWriter(Charsets.UTF_8).use { it.write(content) }
                toast(R.string.export_success)
            } catch (_: IOException) {
                toast(R.string.export_error)
            } catch (_: SecurityException) {
                toast(R.string.export_error)
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this)
        setContentView(web)
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowContentAccess = true
            allowFileAccess = false
            mediaPlaybackRequiresUserGesture = false
        }
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                !localOrigin(request.url)

            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? =
                if (request.url.scheme == "blob") null else serve(request)
        }
        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView, callback: ValueCallback<Array<Uri>>, params: FileChooserParams
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                // SAF providers often report SRT and VTT as generic documents.
                val media = params.acceptTypes.any { it.contains("audio/") || it.contains("video/") }
                try {
                    openDocument.launch(if (media) arrayOf("audio/*", "video/*", "application/octet-stream") else arrayOf("*/*"))
                } catch (_: RuntimeException) {
                    fileCallback = null
                    callback.onReceiveValue(null)
                    toast(R.string.file_chooser_error)
                }
                return true
            }
        }
        web.addJavascriptInterface(ExportBridge(), "EarCraftFiles")
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                web.evaluateJavascript(
                    "(function () { const dialog = document.querySelector('dialog[open]'); " +
                        "if (!dialog) return false; dialog.close(); return true; })()"
                ) { closed ->
                    if (closed != "true" && !isFinishing) {
                        if (web.canGoBack()) web.goBack() else finish()
                    }
                }
            }
        })
        if (savedInstanceState == null || web.restoreState(savedInstanceState) == null) {
            web.loadUrl("$ORIGIN/index.html")
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        web.saveState(outState)
        super.onSaveInstanceState(outState)
    }

    override fun onDestroy() {
        fileCallback?.onReceiveValue(null)
        fileCallback = null
        web.removeJavascriptInterface("EarCraftFiles")
        setContentView(android.widget.FrameLayout(this))
        web.destroy()
        super.onDestroy()
    }

    private fun toast(message: Int) = Toast.makeText(this, message, Toast.LENGTH_SHORT).show()

    inner class ExportBridge {
        @JavascriptInterface
        fun save(filename: String, content: String, mimeType: String) = runOnUiThread {
            if (pendingExport != null) return@runOnUiThread
            val mime = when {
                filename.matches(Regex("earcraft-report-[0-9]{8}\\.json")) &&
                    mimeType.startsWith("application/json") -> "application/json"
                filename.endsWith(".srt") && !filename.any { it == '/' || it == '\\' || it.isISOControl() } &&
                    (mimeType.startsWith("text/plain") || mimeType.startsWith("application/x-subrip")) -> "application/x-subrip"
                else -> return@runOnUiThread
            }
            val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(mime).putExtra(Intent.EXTRA_TITLE, filename)
            pendingExport = content
            try {
                saveDocument.launch(intent)
            } catch (_: RuntimeException) {
                pendingExport = null
                toast(R.string.export_error)
            }
        }
    }

    private fun serve(request: WebResourceRequest): WebResourceResponse {
        if (!localOrigin(request.url)) return emptyResponse(403, "Forbidden")
        if (request.method != "GET" && request.method != "HEAD") return emptyResponse(405, "Method Not Allowed")
        val segments = request.url.encodedPath?.removePrefix("/")?.split('/')?.map(Uri::decode).orEmpty()
        if (segments.isEmpty() || segments.any { segment ->
                segment.isEmpty() || segment == "." || segment == ".." ||
                    segment.any { it == '/' || it == '\\' || it.isISOControl() }
            }) return emptyResponse(403, "Forbidden")

        val name = segments.joinToString("/")
        val mime = mimeTypes[name.substringAfterLast('.', "").lowercase(Locale.ROOT)]
            ?: return emptyResponse(404, "Not Found")
        val encoding = if (mime.startsWith("text/") || mime == "application/json" ||
            mime == "application/manifest+json" || mime == "image/svg+xml") "UTF-8" else null
        val range = request.requestHeaders.entries.firstOrNull { it.key.equals("Range", ignoreCase = true) }?.value
        try {
            val asset = assets.openFd("web/$name")
            val total = asset.length
            val bounds = if (range == null) null else byteRange(range, total)
            if (range != null && bounds == null) {
                asset.close()
                return emptyResponse(416, "Range Not Satisfiable", mapOf("Content-Range" to "bytes */$total"))
            }
            val length = if (bounds == null) total else bounds.last - bounds.first + 1
            val headers = mutableMapOf("Accept-Ranges" to "bytes", "Content-Length" to length.toString())
            if (bounds != null) headers["Content-Range"] = "bytes ${bounds.first}-${bounds.last}/$total"
            val data = if (request.method == "HEAD") {
                asset.close()
                ByteArrayInputStream(byteArrayOf())
            } else {
                val stream = try {
                    asset.createInputStream()
                } catch (error: IOException) {
                    asset.close()
                    throw error
                }
                if (bounds == null) stream else try {
                    var remaining = bounds.first
                    while (remaining > 0) {
                        val skipped = stream.skip(remaining)
                        if (skipped <= 0) throw IOException("Cannot seek to range start")
                        remaining -= skipped
                    }
                    RangeInputStream(stream, length)
                } catch (error: IOException) {
                    stream.close()
                    throw error
                }
            }
            return WebResourceResponse(mime, encoding, if (bounds == null) 200 else 206,
                if (bounds == null) "OK" else "Partial Content", headers, data)
        } catch (_: IOException) {
            return emptyResponse(404, "Not Found")
        }
    }

    private class RangeInputStream(input: InputStream, private var remaining: Long) : FilterInputStream(input) {
        override fun read(): Int {
            if (remaining == 0L) return -1
            return super.read().also { if (it >= 0) remaining-- }
        }

        override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
            if (length == 0) return 0
            if (remaining == 0L) return -1
            return super.read(buffer, offset, minOf(length.toLong(), remaining).toInt())
                .also { if (it > 0) remaining -= it }
        }

        override fun skip(count: Long): Long =
            super.skip(minOf(count, remaining)).also { remaining -= it }

        override fun available(): Int = minOf(super.available().toLong(), remaining).toInt()
        override fun markSupported(): Boolean = false
        override fun reset() { throw IOException("Range stream does not support reset") }
    }

    companion object {
        private const val HOST = "earcraft.local"
        private const val ORIGIN = "https://earcraft.local"
        private val rangePattern = Regex("bytes=([0-9]*)-([0-9]*)", RegexOption.IGNORE_CASE)
        private val mimeTypes = mapOf(
            "html" to "text/html", "css" to "text/css", "js" to "text/javascript",
            "json" to "application/json", "svg" to "image/svg+xml", "webmanifest" to "application/manifest+json",
            "wav" to "audio/wav", "flac" to "audio/flac", "mp3" to "audio/mpeg", "m4a" to "audio/mp4",
            "ogg" to "audio/ogg", "webm" to "video/webm", "mp4" to "video/mp4"
        )

        private fun localOrigin(uri: Uri): Boolean =
            uri.scheme == "https" && uri.encodedAuthority == HOST

        private fun emptyResponse(status: Int, reason: String, extra: Map<String, String> = emptyMap()) =
            WebResourceResponse("text/plain", "UTF-8", status, reason,
                mapOf("Accept-Ranges" to "bytes", "Content-Length" to "0") + extra, ByteArrayInputStream(byteArrayOf()))

        private fun byteRange(header: String, size: Long): LongRange? {
            val match = rangePattern.matchEntire(header.trim()) ?: return null
            if (size <= 0) return null
            val (first, last) = match.destructured
            fun bounded(value: String, limit: Long): Long =
                (value.trimStart('0').ifEmpty { "0" }.toLongOrNull() ?: limit).coerceAtMost(limit)
            if (first.isEmpty()) {
                if (last.isEmpty()) return null
                val suffix = bounded(last, size)
                return if (suffix == 0L) null else (size - suffix)..(size - 1)
            }
            val start = bounded(first, size)
            val end = if (last.isEmpty()) size - 1 else bounded(last, size - 1)
            return if (start >= size || end < start) null else start..end
        }
    }
}
