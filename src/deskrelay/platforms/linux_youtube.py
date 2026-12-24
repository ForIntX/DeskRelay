"""Read the selected Chromium process's exposed YouTube player over AT-SPI."""

from contextlib import closing
from time import monotonic

from jeepney import DBusAddress, message_bus, new_method_call
from jeepney.io.blocking import open_dbus_connection
from jeepney.low_level import MessageType

from ..diagnostics import log

_ROOT = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
_CONTAINERS = {
    "BrowserRootView",
    "NonClientView",
    "BrowserFrameViewLinuxNative",
    "BrowserView",
    "MultiContentsView",
    "ContentsContainerView",
    "ContentsWebView",
}


def read(owner, selection):
    deadline = monotonic() + 0.8

    def request(bus, message):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError()
        reply = bus.send_and_get_reply(message, timeout=remaining)
        if reply.header.message_type == MessageType.error:
            raise RuntimeError("AT-SPI read failed")
        return reply.body[0]

    def call(node, method, interface="org.a11y.atspi.Accessible"):
        target = DBusAddress(node[1], bus_name=node[0], interface=interface)
        return request(bus, new_method_call(target, method))

    with closing(open_dbus_connection()) as bus:
        pid = request(bus, message_bus.GetConnectionUnixProcessID(owner))
        address = call(("org.a11y.Bus", "/org/a11y/bus"), "GetAddress", "org.a11y.Bus")

    with closing(open_dbus_connection(address)) as bus:
        roots = [
            node
            for node in call(_ROOT, "GetChildren")
            if request(bus, message_bus.GetConnectionUnixProcessID(node[0])) == pid
        ]
        selection.unregistered = not roots
        if len(roots) != 1:
            log.info("browser accessibility matches=%d", len(roots))
            return None
        result = []
        matched = False
        queue = [(roots[0], None)]
        for index, (node, document) in enumerate(queue):
            if index >= 220 or node[0] != roots[0][0]:
                return None
            attrs = call(node, "GetAttributes")
            tag = attrs.get("tag")
            cls = attrs.get("class", "")
            if tag == "#document":
                if document:
                    continue
                info = call(node, "GetAttributes", "org.a11y.atspi.Document")
                video = selection.match(info.get("URI", ""), info.get("Title", ""))
                if not video:
                    continue
                if matched:
                    return None
                matched = True
                document = (node, video)
            elif document:
                if attrs.get("id") == "movie_player":
                    result.append(((document, node), cls))
                    continue
                if (
                    tag
                    not in (
                        "body",
                        "div",
                        "ytd-app",
                        "ytd-page-manager",
                        "ytd-watch-flexy",
                        "ytd-player",
                    )
                    or attrs.get("id") == "secondary"
                ):
                    continue
            elif index and cls not in _CONTAINERS:
                continue
            queue.extend((child, document) for child in call(node, "GetChildren"))
        return result[0] if len(result) == 1 else None
