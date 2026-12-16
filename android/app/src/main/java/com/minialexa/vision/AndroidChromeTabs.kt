package com.minialexa.vision

import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONObject

/** The Android Chrome tab switcher exposes cards only while its overview is visible. */
object AndroidChromeTabs {
    private data class Card(
        val title: String, val selected: Boolean, val open: AlexaAccessibilityService.Match?, val close: AlexaAccessibilityService.Match?,
    )
    data class Reply(val ok: Boolean, val message: String, val point: Pair<Int, Int>? = null, val target: JSONObject? = null)

    fun perform(arguments: JSONObject, prepare: Boolean): Reply {
        val command = arguments.optJSONObject("browser_tab") ?: return Reply(false, "Specify a Chrome tab.")
        val browser = command.optString("browser")
        if (browser !in setOf("", "browser", "chrome", "google chrome", "web browser")) {
            return Reply(false, "Tab controls on this device target Google Chrome.")
        }
        val service = AlexaAccessibilityService.instance ?: return Reply(false, "Enable Kestrel Desk screen controls in Android settings.")
        if (service.rootInActiveWindow?.packageName != "com.android.chrome") return Reply(false, "Open Google Chrome first.")
        val nodes = service.visibleNodes()
        val action = command.optString("action")
        val guide = command.optBoolean("guide")
        if (action == "bulk_close") return Reply(false, "Specify one tab to close.")
        if (action == "new") {
            val button = nodes.singleOrNull {
                it.viewIdResourceName?.substringAfterLast('/') in setOf("new_tab_button", "new_tab_view")
            } ?: return Reply(false, "Open Chrome's tab switcher to use its New Tab button.")
            return respond(button, "New tab", guide)
        }
        val cards = nodes.filter {
            it.viewIdResourceName?.substringAfterLast('/') in setOf("tab_title", "tab_title_view")
        }.mapNotNull(::card).distinctBy { it.open?.payload()?.toString() }
        if (cards.isEmpty()) return Reply(false, "Open Chrome's tab switcher, then specify a visible tab.")
        if (action == "list") return Reply(true, "Visible tabs: " + cards.take(8).joinToString(", ") { it.title.take(70) })
        val selector = command.optString("target")
        val selected = cards.indices.filter { cards[it].selected }.singleOrNull()
        if (action == "current") {
            val current = selected?.let { cards[it] } ?: return Reply(false, "Chrome did not expose an unambiguous current tab.")
            return Reply(true, "Current tab: ${current.title}.")
        }
        val targets = TabSelector.matches(cards.map(Card::title), selector, selected)
        val tab = targets.singleOrNull()?.let { cards[it] } ?: return Reply(false,
            if (targets.isEmpty()) "I couldn't identify that visible tab. Try its title or tab number."
            else "More than one tab matches. Say more of the title.")
        if (action != "close") {
            val open = tab.open ?: return Reply(false, "Chrome did not expose a control to select that tab.")
            return respond(open.node, tab.title, guide)
        }

        val close = tab.close ?: return Reply(false, "I couldn't verify that tab's close button.")
        if (cards.size <= 1) return Reply(false, "Keep another visible tab open before closing this one.")
        if (guide) return respond(close.node, "Close ${tab.title} tab", true)
        val target = close.payload().put("tabTitle", tab.title)
        if (prepare) return Reply(true, "Confirm closing the Chrome tab ${tab.title.take(80)}?", target = target)
        if (!arguments.optBoolean("confirmed") || arguments.optJSONObject("target")?.toString() != target.toString()) {
            return Reply(false, "The Chrome tab changed before confirmation.")
        }
        return respond(close.node, "Close ${tab.title} tab", false)
    }

    private fun card(title: AccessibilityNodeInfo): Card? {
        val name = AlexaAccessibilityService.label(title).trim()
        if (name.isBlank()) return null
        var ancestor = title.parent
        repeat(5) {
            val node = ancestor ?: return null
            if (node.viewIdResourceName?.substringAfterLast('/') in setOf("tab_grid_card", "tab_item", "tab_grid_card_item")) {
                val controls = buildList {
                    for (id in listOf("action_button", "tab_close_button", "close_button")) {
                        addAll(node.findAccessibilityNodeInfosByViewId("com.android.chrome:id/$id"))
                    }
                }
                val close = controls.distinct().singleOrNull {
                    val label = AlexaAccessibilityService.label(it)
                    label.startsWith("Close", ignoreCase = true) && it.isVisibleToUser
                }
                val control = AlexaAccessibilityService.clickableAncestor(node)
                return Card(name, title.isSelected || node.isSelected, control?.let { AlexaAccessibilityService.match(it, name) },
                    close?.let { AlexaAccessibilityService.match(it, "Close $name") })
            }
            ancestor = node.parent
        }
        return null
    }

    private fun respond(node: AccessibilityNodeInfo, name: String, guide: Boolean): Reply {
        if (guide) {
            val match = AlexaAccessibilityService.match(node, name) ?: return Reply(false, "I couldn't verify that tab control's position.")
            return Reply(true, "Here is $name.", match.bounds.centerX() to match.bounds.centerY())
        }
        val ok = node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        return Reply(ok, if (ok) "Chrome accepted the tab action." else "Chrome did not accept the tab action.")
    }

}
