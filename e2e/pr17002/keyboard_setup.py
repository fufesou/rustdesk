"""Configure Gboard and the emulator's physical keyboard in Android Settings."""

import re

from ime import GBOARD, HEIGHT, WIDTH, screen, shell, tap, wait_for

GBOARD_PACKAGE = GBOARD.split("/")[0]
GBOARD_SETTINGS = f"{GBOARD_PACKAGE}/com.google.android.apps.inputmethod.latin.preference.SettingsActivity"
ANDROID_SETTINGS = "com.android.settings"
PIXEL_LAUNCHER_ROOT = "./node[@package='com.google.android.apps.nexuslauncher']"
EDITABLE_LABEL_CLASSES = {"android.widget.EditText", "android.widget.AutoCompleteTextView"}
HARDWARE_KEYBOARD = "AT Translated Set 2 keyboard"
LAYOUT_SCROLL_START = HEIGHT * 13 // 16
LAYOUT_SCROLL_END = HEIGHT // 4
LAYOUT_SCROLL_DURATION_MS = 540


def matching_labels(ui, package, label, *, selected):
    for node in ui.iter("node"):
        if node.get("package") != package or node.get("class") in EDITABLE_LABEL_CLASSES:
            continue
        if selected and node.get("selected") != "true":
            continue
        if label.casefold() in (node.get("text", "").casefold(), node.get("content-desc", "").casefold()):
            yield node


def label_bounds(package, label, *, clickable=False, selected=False, root=None):
    ui = screen() if root is None else root
    parents = {child: parent for parent in ui.iter("node") for child in parent}
    for node in matching_labels(ui, package, label, selected=selected):
        while clickable and node is not None and node.get("clickable") != "true":
            node = parents.get(node)
        if node is None:
            continue
        left, top, right, bottom = map(int, re.findall(r"-?\d+", node.get("bounds", "")))
        if right > left and bottom > top:
            return left, top, right, bottom
    return None


def gboard_bounds(label, *, selected=False):
    return label_bounds(GBOARD_PACKAGE, label, selected=selected)


def tap_center(bounds):
    left, top, right, bottom = bounds
    tap((left + right) / 2, (top + bottom) / 2)


def tap_gboard_label(label):
    tap_center(wait_for(f"Gboard did not show {label!r}", lambda: gboard_bounds(label)))


def gboard_search_is_focused():
    return any(
        node.get("package") == GBOARD_PACKAGE
        and node.get("class") in EDITABLE_LABEL_CLASSES
        and node.get("focused") == "true"
        for node in screen().iter("node")
    )


def focus_gboard_languages():
    for row in screen().iter("node"):
        if row.get("focused") != "true" or row.get("clickable") != "true":
            continue
        if next(matching_labels(row, GBOARD_PACKAGE, "Languages", selected=False), None) is not None:
            return True
    shell("input", "keyevent", "KEYCODE_TAB")
    return False


def enable_korean():
    # Open the settings root even when the previous run left its Languages page on the stack.
    shell("am", "start", "-W", "--activity-clear-task", "-n", GBOARD_SETTINGS)
    wait_for("Gboard Settings did not show the Languages row", lambda: gboard_bounds("Languages"))
    # The list can move on startup. Activate the focused row by name.
    wait_for("Gboard did not focus its Languages row", focus_gboard_languages)
    shell("input", "keyevent", "KEYCODE_DPAD_CENTER")
    add_keyboard = wait_for(
        "Gboard did not open the focused Languages row",
        lambda: gboard_bounds("Add keyboard"),
    )
    if gboard_bounds("Korean, 2-Bulsik"):
        return
    tap_center(add_keyboard)
    tap_gboard_label("Search for a language")
    wait_for("Gboard language search did not take focus", gboard_search_is_focused)
    shell("input", "text", "Korean")
    tap_gboard_label("Korean")
    wait_for("Gboard did not select the Korean 2-Bulsik layout", lambda: gboard_bounds("2-Bulsik", selected=True))
    tap_gboard_label("Done")
    wait_for("Gboard did not enable the Korean 2-Bulsik layout", lambda: gboard_bounds("Korean, 2-Bulsik"))


def open_physical_keyboard_settings():
    shell("am", "start", "-W", "--activity-clear-task", "-a", "android.settings.HARD_KEYBOARD_SETTINGS")


def open_android_setting(label, next_label):
    def advance():
        ui = screen()
        if label_bounds(ANDROID_SETTINGS, next_label, root=ui):
            return True
        if bounds := label_bounds(ANDROID_SETTINGS, label, clickable=True, root=ui):
            print(f"Opening Android setting {label!r}", flush=True)
            tap_center(bounds)
        # Pixel Launcher can resume over Settings during cold boot.
        elif label == HARDWARE_KEYBOARD and ui.find(PIXEL_LAUNCHER_ROOT) is not None:
            print("Pixel Launcher took focus. Reopening physical keyboard settings.", flush=True)
            open_physical_keyboard_settings()
        return False

    wait_for(f"Android Settings did not open {next_label!r} from {label!r}", advance)


def find_german_layout():
    if bounds := label_bounds(ANDROID_SETTINGS, "German", clickable=True):
        return bounds
    x = str(WIDTH // 2)
    shell("input", "swipe", x, str(LAYOUT_SCROLL_START), x, str(LAYOUT_SCROLL_END), str(LAYOUT_SCROLL_DURATION_MS))
    return None


def enable_german_hardware():
    open_physical_keyboard_settings()
    open_android_setting(HARDWARE_KEYBOARD, "Multilingual typing")
    open_android_setting("Multilingual typing", "Physical keyboard layouts")
    tap_center(wait_for("Android did not list the German physical keyboard layout", find_german_layout))
    shell("input", "keyevent", "KEYCODE_BACK")
    wait_for(
        "Android did not confirm the German physical keyboard layout",
        lambda: label_bounds(ANDROID_SETTINGS, "German"),
    )
