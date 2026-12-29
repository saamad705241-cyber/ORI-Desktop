package com.ori.companion

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.os.BatteryManager
import android.provider.AlarmClock
import android.provider.Settings
import java.text.DateFormat
import java.util.Date

/** Only commands typed or dictated into the foreground form can reach this list. */
class QuickActions(private val host: Activity) {
    private val prefs = host.getSharedPreferences("ori_shortcuts", Context.MODE_PRIVATE)
    private val volume = Regex("volume ([0-9]{1,3})")
    private val timer = Regex("timer ([0-9]{1,3})")
    private val alarm = Regex("alarm ([01]?[0-9]|2[0-3]):([0-5][0-9])")
    private val simple = setOf("time", "battery", "settings", "wifi", "calendar", "camera", "dialer", "brief")
    private val help = "Try brief, time, battery, volume 40, timer 10, alarm 07:15, settings, wifi, calendar, camera or dialer. Save a routine with study = battery, volume 30, timer 25. Run it with study."
    private fun known(s: String) = s in simple || volume.matches(s) || timer.matches(s) || alarm.matches(s)
    fun run(input: String): String {
        val text = input.trim().lowercase()
        if (text.startsWith("forget routine ")) {
            prefs.edit().remove(text.removePrefix("forget routine ").trim()).apply()
            return "Routine removed."
        }
        if (text.contains('=')) {
            val key = text.substringBefore('=').trim()
            val actions = text.substringAfter('=').split(',').map { it.trim() }
            if (key.length !in 1..40 || known(key) || actions.size !in 1..5 || !actions.all { known(it) } ||
                actions.dropLast(1).any { it !in setOf("time", "battery", "brief") && !volume.matches(it) })
                return help
            prefs.edit().putString(key, actions.joinToString(",")).apply()
            return "Routine saved. Type $key and press Run command."
        }
        val steps = prefs.getString(text, null)?.split(',') ?: listOf(text)
        if (steps.any { !known(it) }) return help
        return steps.joinToString("\n") { step(it) }
    }

    private fun step(s: String): String {
        if (s == "brief") return step("time") + " · " + step("battery")
        if (s == "time") return DateFormat.getDateTimeInstance().format(Date())
        if (s == "battery") {
            val n = host.getSystemService(BatteryManager::class.java).getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
            return if (n in 0..100) "Battery $n%" else "Battery level unavailable."
        }
        if (volume.matches(s)) {
            val level = s.substringAfter(" ").toInt()
            if (level !in 0..100) return "Choose a volume from 0 to 100."
            val a = host.getSystemService(AudioManager::class.java)
            a.setStreamVolume(AudioManager.STREAM_MUSIC, a.getStreamMaxVolume(AudioManager.STREAM_MUSIC)*level/100, AudioManager.FLAG_SHOW_UI)
            return "Requested media volume $level%."
        }
        val intent = when {
            s == "settings" -> Intent(Settings.ACTION_SETTINGS)
            s == "wifi" -> Intent(Settings.ACTION_WIFI_SETTINGS)
            s == "dialer" -> Intent(Intent.ACTION_DIAL)
            s == "calendar" -> Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, Intent.CATEGORY_APP_CALENDAR)
            s == "camera" -> Intent(android.provider.MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA)
            timer.matches(s) -> {
                val minutes = s.substringAfter(" ").toInt()
                if (minutes !in 1..720) return "Choose 1 to 720 minutes."
                Intent(AlarmClock.ACTION_SET_TIMER).putExtra(AlarmClock.EXTRA_LENGTH, minutes * 60)
            }
            alarm.matches(s) -> Intent(AlarmClock.ACTION_SET_ALARM)
                .putExtra(AlarmClock.EXTRA_HOUR, s.substringAfter(" ").substringBefore(":").toInt())
                .putExtra(AlarmClock.EXTRA_MINUTES, s.substringAfter(":").toInt())
            else -> return help
        }
        host.startActivity(intent)
        return "Opened $s. Finish in the system app."
    }
}
