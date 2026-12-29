package com.ori.companion

import android.accessibilityservice.AccessibilityService
import android.graphics.PixelFormat
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.widget.Button
import android.widget.LinearLayout
import android.widget.Toast

/** Local, one-shot actions only. Never export the accessibility tree to the PC or a model. */
class PhonePilot : AccessibilityService() {
    companion object { var instance: PhonePilot? = null; private set }
    private val timer = Handler(Looper.getMainLooper())
    private var overlay: LinearLayout? = null
    private val blocked = Regex("bank|password|permission|wallet|authenticator|payment|paytm|gpay|phonepe|settings|packageinstaller|systemui|parental|familylink|credential|keystore|lockscreen", RegexOption.IGNORE_CASE)
    private val manual = Regex("send|post|delete|remove|pay|purchase|buy|save|install|grant|allow|confirm|approve|sign in|log in|share|submit|continue|accept|verify|pin|otp|unlock|पासवर्ड|भेज|हटा|खरीद|भुगतान", RegexOption.IGNORE_CASE)
    override fun onServiceConnected() { instance = this }
    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit
    override fun onInterrupt() = cancel()
    override fun onDestroy() { cancel(); instance = null; super.onDestroy() }

    fun cancel() {
        timer.removeCallbacksAndMessages(null)
        overlay?.let { runCatching { getSystemService(WindowManager::class.java).removeView(it) } }
        overlay = null
    }

    fun arm(instruction: String) {
        cancel()
        val fill = instruction.startsWith("fill ", true)
        val label = instruction.substringAfter(" ", "").substringBefore(" = ").trim()
        val value = if (fill) instruction.substringAfter(" = ", "").trim() else ""
        if (fill && (value.length !in 1..80 || manual.containsMatchIn(value) ||
                Regex("(?i)pass(word|code)|api.?key|secret|token|[0-9]{4,}|[\\p{C}]").containsMatchIn(value))) {
            toast("Use fill Label = short non-sensitive text.")
            return
        }
        val scroll = instruction.lowercase() in setOf("scroll up", "scroll down")
        if (!scroll && ((!fill && !instruction.startsWith("tap ", true)) || label.isBlank() ||
                label.length > 64 || manual.containsMatchIn(label))) {
            toast("Use tap plus a safe, exact label or scroll up/down.")
            return
        }
        val bar = LinearLayout(this).apply {
            setBackgroundColor(0xff0b201c.toInt())
            addView(Button(context).apply {
                text = "ORI · $instruction"
                setOnClickListener {
                    cancel()
                    val ok = runCatching { execute(instruction, label, scroll, value) }.getOrDefault(false)
                    toast(if (ok) "Action dispatched. Check the screen." else "No unique safe target. Continue manually.")
                }
            })
            addView(Button(context).apply { text = "Stop"; setOnClickListener { cancel() } })
        }
        val params = WindowManager.LayoutParams(-2, -2, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE, PixelFormat.TRANSLUCENT)
        params.gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
        getSystemService(WindowManager::class.java).addView(bar, params)
        overlay = bar
        timer.postDelayed({ cancel() }, 30000)
        toast("Switch to the target app and press the ORI action once.")
    }

    private fun execute(command: String, label: String, scroll: Boolean, value: String): Boolean {
        if (getSystemService(android.app.KeyguardManager::class.java).isKeyguardLocked) return false
        val fill = value.isNotEmpty()
        val root = rootInActiveWindow ?: return false
        val pkg = root.packageName?.toString() ?: return false
        if (pkg == packageName || blocked.containsMatchIn(pkg)) return false
        val nodes = ArrayDeque<AccessibilityNodeInfo>()
        nodes.add(root)
        var match: AccessibilityNodeInfo? = null
        var scanned = 0
        while (nodes.isNotEmpty()) {
            if (++scanned > 500) return false
            val n = nodes.removeFirst()
            if (n.isPassword) return false
            if (n.isVisibleToUser && n.isEnabled && n.packageName?.toString() == pkg) {
                val names = listOfNotNull(n.text?.toString(), n.contentDescription?.toString(), n.hintText?.toString())
                if (if (scroll) n.isScrollable else (if (fill) n.isEditable && (n.text.isNullOrEmpty() || n.isShowingHintText) else n.isClickable && !n.isEditable) &&
                    names.any { it.trim().equals(label, true) } && names.none { manual.containsMatchIn(it) }) {
                    if (match != null) return false
                    match = n
                }
            }
            for (i in 0 until n.childCount) n.getChild(i)?.let { nodes.add(it) }
        }
        val target = match ?: return false
        if (!target.refresh() || target.isPassword || !target.isVisibleToUser ||
            rootInActiveWindow?.windowId != root.windowId) return false
        if (!scroll && listOfNotNull(target.text, target.contentDescription, target.hintText).none { it.toString().trim().equals(label, true) }) return false
        if (fill) {
            if (!target.isEditable || (!target.text.isNullOrEmpty() && !target.isShowingHintText)) return false
            val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, value) }
            return target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args) && target.refresh() &&
                !target.isPassword && target.text?.toString() == value
        }
        return target.performAction(when {
            !scroll -> AccessibilityNodeInfo.ACTION_CLICK
            command.endsWith("up", true) -> AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
            else -> AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
        })
    }
    private fun toast(message: String) = Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
}
