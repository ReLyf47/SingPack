#include <stdbool.h>
#include <stdint.h>

#ifdef __linux__
#include <string.h>
#include <wayland-client.h>
#include <xdg-shell.h>
#include <xdg-decoration.h>

// Blood 0.0.26 doesn't expose its Wayland toplevel or decoration mode.
// SingPack opens one window per process. Keep Blood's listener callbacks intact.
static struct xdg_toplevel *window;
static struct wl_seat *seat;
static uint32_t serial;
static bool decorated, maximized;
static const struct xdg_toplevel_listener *top;
static const struct zxdg_toplevel_decoration_v1_listener *deco;
static const struct wl_pointer_listener *pointer;

static void configure(void *data, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *states) {
    const uint32_t *state;
    bool was_maximized = maximized;
    maximized = false;
    wl_array_for_each(state, states) {
        if (*state == XDG_TOPLEVEL_STATE_MAXIMIZED) maximized = true;
    }
    // A zero-sized restore leaves sizing to the client.
    if (was_maximized && !maximized && !w && !h) { w = 1060; h = 740; }
    top->configure(data, t, w, h, states);
}

static void decoration(void *data, struct zxdg_toplevel_decoration_v1 *d, uint32_t mode) {
    decorated = mode == ZXDG_TOPLEVEL_DECORATION_V1_MODE_SERVER_SIDE;
    deco->configure(data, d, mode);
}

static void button(void *data, struct wl_pointer *p, uint32_t s, uint32_t time, uint32_t btn, uint32_t state) {
    if (state == WL_POINTER_BUTTON_STATE_PRESSED) serial = s;
    pointer->button(data, p, s, time, btn, state);
}

typedef void (*Callback)(void);
int __real_wl_proxy_add_listener(struct wl_proxy *, Callback *, void *);
int __wrap_wl_proxy_add_listener(struct wl_proxy *p, Callback *callbacks, void *data) {
    const char *name = wl_proxy_get_class(p);
    if (!strcmp(name, "xdg_toplevel")) {
        static struct xdg_toplevel_listener listener;
        window = (struct xdg_toplevel *)p;
        top = (const struct xdg_toplevel_listener *)callbacks;
        listener = *top;
        listener.configure = configure;
        callbacks = (Callback *)&listener;
    } else if (!strcmp(name, "zxdg_toplevel_decoration_v1")) {
        static const struct zxdg_toplevel_decoration_v1_listener listener = { .configure = decoration };
        deco = (const struct zxdg_toplevel_decoration_v1_listener *)callbacks;
        callbacks = (Callback *)&listener;
    } else if (!strcmp(name, "wl_seat")) {
        seat = (struct wl_seat *)p;
    } else if (!strcmp(name, "wl_pointer")) {
        static struct wl_pointer_listener listener;
        pointer = (const struct wl_pointer_listener *)callbacks;
        listener = *pointer;
        listener.button = button;
        callbacks = (Callback *)&listener;
    }
    return __real_wl_proxy_add_listener(p, callbacks, data);
}

void __real_wl_display_disconnect(struct wl_display *);
void __wrap_wl_display_disconnect(struct wl_display *display) {
    window = NULL;  // Blood can fall back to X11 after a failed Wayland open.
    __real_wl_display_disconnect(display);
}

bool singpack_window_client_titlebar(void) { return window && !decorated; }
void singpack_window_minimize(void) { xdg_toplevel_set_minimized(window); }
void singpack_window_maximize(void) {
    if (maximized) xdg_toplevel_unset_maximized(window);
    else xdg_toplevel_set_maximized(window);
}
void singpack_window_move(void) {
    if (seat) xdg_toplevel_move(window, seat, serial);
}
#else
bool singpack_window_client_titlebar(void) { return false; }
void singpack_window_minimize(void) {}
void singpack_window_maximize(void) {}
void singpack_window_move(void) {}
#endif
