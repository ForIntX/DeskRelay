from ..diagnostics import log
from . import restart


def finish(store, desktop, title, action, preview, continuation=None):
    """Save a durable event before a power request. Never retry failed commands."""
    log.info("final action=%s test=%s", action, preview)
    if preview:
        result = "Deneme tamamlandı"
        store.record(title, result)
        log.info("final action skipped in test mode")
        return result
    if store.get("autonomy_emergency_stop", False) is True and action in (
        "shutdown",
        "restart",
        "sleep",
        "lock",
    ):
        store.record(title, "İzleme kesintiye uğradı")
        raise RuntimeError("Emergency stop is active. Power action blocked.")
    if action == "notify":
        store.record(title, "İş tamamlandı")
        log.info("notification ready")
        return "İş tamamlandı"
    if action in ("shutdown", "restart") and not store.get("pinned") and not desktop.unavailable:
        store.capture(desktop.scan())
    result = {
        "restart": "Yeniden başlatma isteği",
        "shutdown": "Kapatma isteği",
        "sleep": "Uyku isteği",
        "lock": "Kilitleme isteği",
    }[action]
    store.record(title, result)
    schedule = continuation and (
        action == "restart" or (action == "shutdown" and "checkpoint" in continuation)
    )
    if schedule:
        restart.schedule(store, desktop, continuation, shutdown=action == "shutdown")
    try:
        desktop.power(action)
    except Exception:
        log.error("power request failed action=%s", action)
        if schedule:
            store.save(restart_once=None)
        raise
    log.info("power request accepted action=%s", action)
    return result
