def finish(store, desktop, title, action, preview):
    """Save a durable event before a power request. Never retry failed commands."""
    if preview:
        result = "Deneme tamamlandı"
        store.record(title, result)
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
    return result
