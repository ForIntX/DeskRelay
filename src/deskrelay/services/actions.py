from ..diagnostics import log


def finish(store, desktop, title, action, preview):
    """Save a durable event before a power request. Never retry failed commands."""
    log.info("final action=%s test=%s", action, preview)
    if preview:
        result = "Deneme tamamlandı"
        store.record(title, result)
        log.info("final action skipped in test mode")
        return result
    if action == "notify":
        store.record(title, "İş tamamlandı")
        return "İş tamamlandı"
    if action == "shutdown" and not store.get("pinned") and not desktop.unavailable:
        store.capture(desktop.scan())
    result = {"shutdown": "Kapatma isteği", "sleep": "Uyku isteği", "lock": "Kilitleme isteği"}[
        action
    ]
    store.record(title, result)
    desktop.power(action)
    log.info("power request accepted action=%s", action)
    return result
