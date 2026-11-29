"""Desktop-panel status through GTK/AppIndicator; no target-window overlay."""

import ctypes
import ctypes.util
import threading


def start(state_dir):
    library = ctypes.util.find_library("gtk-3")
    if not library:
        return None
    thread = threading.Thread(target=_run, args=(state_dir, library),
                              name="amplifier-reach-status", daemon=True)
    thread.start()
    return thread


def _run(state_dir, library):
    from amplifier_reach.client import AmplifierReach
    from amplifier_reach.dashboard import open_local_dashboard
    from amplifier_reach.indicator import read_activity

    p = ctypes.c_void_p
    gtk = ctypes.CDLL(library)
    glib = ctypes.CDLL(ctypes.util.find_library("glib-2.0"))
    gobject = ctypes.CDLL(ctypes.util.find_library("gobject-2.0"))
    gtk.gtk_init_check.argtypes = [p, p]
    if not gtk.gtk_init_check(None, None):
        return
    gtk.gtk_menu_new.restype = p
    gtk.gtk_menu_item_new_with_label.argtypes = [ctypes.c_char_p]
    gtk.gtk_menu_item_new_with_label.restype = p
    gtk.gtk_menu_shell_append.argtypes = [p, p]
    gtk.gtk_widget_show_all.argtypes = [p]
    gtk.gtk_widget_set_sensitive.argtypes = [p, ctypes.c_int]
    gtk.gtk_menu_item_set_label.argtypes = [p, ctypes.c_char_p]
    gtk.gtk_menu_popup_at_pointer.argtypes = [p, p]
    gobject.g_signal_connect_data.argtypes = [p, ctypes.c_char_p, p, p, p, ctypes.c_int]
    menu = gtk.gtk_menu_new()
    status = gtk.gtk_menu_item_new_with_label("Amplifier Reach — Ready".encode())
    gtk.gtk_widget_set_sensitive(status, 0)
    gtk.gtk_menu_shell_append(menu, status)
    callbacks = []

    def run(command):
        try:
            if command == "open":
                open_local_dashboard(state_dir)
            else:
                AmplifierReach(state_dir=state_dir).stop()
        except Exception:
            pass

    for label, command in [("Open Amplifier Reach", "open"), ("Interrupt current work", "interrupt")]:
        item = gtk.gtk_menu_item_new_with_label(label.encode())
        gtk.gtk_menu_shell_append(menu, item)

        @ctypes.CFUNCTYPE(None, p, p)
        def activate(_item, _data, selected=command):
            threading.Thread(target=run, args=(selected,), daemon=True).start()

        callbacks.append(activate)
        gobject.g_signal_connect_data(item, b"activate", activate, None, None, 0)
    gtk.gtk_widget_show_all(menu)
    indicator_library = (ctypes.util.find_library("ayatana-appindicator3") or
                         ctypes.util.find_library("appindicator3"))
    tray = None
    indicator = None
    if indicator_library:
        indicator = ctypes.CDLL(indicator_library)
        indicator.app_indicator_new.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
        indicator.app_indicator_new.restype = p
        indicator.app_indicator_set_status.argtypes = [p, ctypes.c_int]
        indicator.app_indicator_set_menu.argtypes = [p, p]
        indicator.app_indicator_set_icon_full.argtypes = [p, ctypes.c_char_p, ctypes.c_char_p]
        tray = indicator.app_indicator_new(b"amplifier-reach", b"input-mouse", 0)
        indicator.app_indicator_set_menu(tray, menu)
        indicator.app_indicator_set_status(tray, 1)
    else:
        gtk.gtk_status_icon_new_from_icon_name.argtypes = [ctypes.c_char_p]
        gtk.gtk_status_icon_new_from_icon_name.restype = p
        gtk.gtk_status_icon_set_tooltip_text.argtypes = [p, ctypes.c_char_p]
        gtk.gtk_status_icon_set_from_icon_name.argtypes = [p, ctypes.c_char_p]
        tray = gtk.gtk_status_icon_new_from_icon_name(b"input-mouse")

        @ctypes.CFUNCTYPE(None, p, ctypes.c_uint, ctypes.c_uint, p)
        def popup(_tray, _button, _time, _data):
            gtk.gtk_menu_popup_at_pointer(menu, None)

        @ctypes.CFUNCTYPE(None, p, p)
        def open_menu(_tray, _data):
            gtk.gtk_menu_popup_at_pointer(menu, None)

        callbacks.extend([popup, open_menu])
        gobject.g_signal_connect_data(tray, b"popup-menu", popup, None, None, 0)
        gobject.g_signal_connect_data(tray, b"activate", open_menu, None, None, 0)

    @ctypes.CFUNCTYPE(ctypes.c_int, p)
    def refresh(_data):
        state = read_activity(state_dir)["state"]
        label = {"working": "Agent working", "waiting": "Waiting for idle",
                 "cancelling": "Interrupting", "idle": "Ready"}.get(state, "Ready")
        text = ("Amplifier Reach — " + label).encode()
        icon = b"media-playback-start" if state != "idle" else b"input-mouse"
        gtk.gtk_menu_item_set_label(status, text)
        if indicator:
            indicator.app_indicator_set_icon_full(tray, icon, text)
        else:
            gtk.gtk_status_icon_set_tooltip_text(tray, text)
            gtk.gtk_status_icon_set_from_icon_name(tray, icon)
        return 1

    callbacks.append(refresh)
    glib.g_timeout_add.argtypes = [ctypes.c_uint, p, p]
    glib.g_timeout_add(500, refresh, None)
    gtk.gtk_main()
