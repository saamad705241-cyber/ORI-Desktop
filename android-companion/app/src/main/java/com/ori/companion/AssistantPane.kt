package com.ori.companion

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.provider.Settings
import android.speech.RecognizerIntent
import android.speech.tts.TextToSpeech
import android.widget.*
import org.json.JSONArray
import org.json.JSONObject
import java.net.URL
import java.util.concurrent.Executors
import javax.net.ssl.HttpsURLConnection

class AssistantPane(private val host: Activity, root: LinearLayout) {
    private val prefs = host.getSharedPreferences("ori_companion", Activity.MODE_PRIVATE)
    private val executor = Executors.newSingleThreadExecutor()
    private val brain = LocalBrain(host.applicationContext)
    private val speaker = TextToSpeech(host) {}
    private val answer = TextView(host).apply {
        setTextColor(Color.WHITE); textSize = 16f
        text = "Ask offline, save notes, or use Pilot for a single tap or scroll."
        setTextIsSelectable(true)
    }
    private val input = EditText(host).apply {
        hint = "Ask ORI or type tap Details"; setHintTextColor(0xff8cb5a6.toInt()); setTextColor(Color.WHITE)
    }
    private val shared = CheckBox(host).apply {
        text = "Include paired notes and shared chat in answers"; setTextColor(Color.WHITE)
    }

    init {
        root.addView(answer); root.addView(input)
        fun row(vararg actions: Pair<String, () -> Unit>) {
            val line = LinearLayout(host)
            for ((title, task) in actions) line.addView(Button(host).apply {
                text = title; isAllCaps = false
                setOnClickListener { runCatching { task() }.onFailure { answer.text = "Option unavailable on this device." } }
            }, LinearLayout.LayoutParams(0, -2, 1f))
            root.addView(line)
        }
        row("Ask offline" to { ask() }, "Speak" to {
            host.startActivityForResult(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true), 71)
        }, "Read aloud" to { speaker.speak(answer.text.toString(), TextToSpeech.QUEUE_FLUSH, null, "reply"); Unit })
        row("Import model" to {
            host.startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE).setType("*/*"), 72)
        }, "Save note" to { saveNote() }, "View history" to { answer.text = contextText(true) })
        root.addView(shared)
        row("Sync with PC" to { sync() }, "Clear local data" to {
            prefs.edit().remove("records").remove("remote").apply(); answer.text = "Local chat and notes cleared."
        })
        row("Pilot" to {
            val service = PhonePilot.instance
            if (service == null) answer.text = "Enable ORI in Accessibility first. Type tap Details or scroll down and press Pilot."
            else service.arm(input.text.toString().trim())
        }, "Accessibility" to { host.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) })
    }

    private fun records(key: String) = JSONArray(prefs.getString(key, "[]") ?: "[]")
    @Synchronized private fun add(kind: String, text: String) {
        val items = records("records")
        items.put(JSONObject().put("kind", kind).put("text", text.take(900)).put("id", java.util.UUID.randomUUID().toString()))
        while (items.length() > 100) items.remove(0)
        prefs.edit().putString("records", items.toString()).apply()
    }
    private fun contextText(includeRemote: Boolean): String {
        val seen = mutableSetOf<String>()
        val lines = mutableListOf<String>()
        for (key in if (includeRemote) listOf("records", "remote") else listOf("records")) {
            val data = records(key)
            for (i in 0 until data.length()) {
                val o = data.getJSONObject(i)
                if (seen.add(o.optString("id"))) lines.add(o.getString("kind") + " · " + o.getString("text"))
            }
        }
        return lines.takeLast(40).joinToString("\n").ifEmpty { "No saved entries" }
    }
    private fun background(busy: String, job: () -> String) {
        answer.text = busy
        executor.execute {
            val result = try { job() } catch (e: Throwable) { "Could not complete. " + (e.message ?: "Check the connection or model.").take(120) }
            host.runOnUiThread { if (!host.isDestroyed) answer.text = result }
        }
    }
    private fun saveNote() {
        val text = input.text.toString().trim()
        if (text.isNotEmpty()) { add("note", text); answer.text = "Saved on this device." }
    }
    private fun ask() {
        val q = input.text.toString().trim()
        if (q.isEmpty()) return
        val context = contextText(shared.isChecked).takeLast(900)
        background("Thinking on this phone…") {
            val result = brain.ask(q, context)
            add("user", q); add("assistant", result)
            result
        }
    }
    private fun sync() {
        if (!shared.isChecked) { answer.text = "Select the sharing checkbox first. Sync exchanges this phone's recent notes and chats with your paired desktop."; return }
        background("Syncing…") {
            val url = URL(prefs.getString("base_url", "") + "/api/companion/sync")
            require(url.protocol == "https") { "Pair over HTTPS first." }
            val token = prefs.getString("token_encrypted", null)?.let { TokenVault.decrypt(it) } ?: error("Pair again.")
            val conn = url.openConnection() as HttpsURLConnection
            try {
                conn.instanceFollowRedirects = false; conn.requestMethod = "POST"
                conn.connectTimeout = 5000; conn.readTimeout = 9000; conn.doOutput = true
                conn.setRequestProperty("Authorization", "Bearer $token")
                conn.setRequestProperty("Content-Type", "application/json")
                conn.outputStream.use { it.write(JSONObject().put("entries", records("records")).toString().toByteArray()) }
                check(conn.responseCode == 200) { "Enable sharing on the desktop and check pairing." }
                val data = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
                prefs.edit().putString("remote", data.getJSONArray("entries").toString()).apply()
                "Synced. View history to see your shared notes and chat."
            } finally { conn.disconnect() }
        }
    }
    fun receive(code: Int, data: Intent?) {
        if (code == 71) input.setText(data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull())
        if (code == 72) data?.data?.let { uri -> background("Importing local model…") {
            brain.install(uri); "Model imported. Ask offline is ready."
        } }
    }
    fun close() { speaker.shutdown(); executor.execute { brain.close() }; executor.shutdown() }
}
