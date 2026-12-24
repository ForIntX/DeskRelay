"""One explicitly opened YouTube embed. Only local playback samples cross this boundary."""

import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from ..diagnostics import failure
from ..i18n import language, tr
from .browser import Channel, _channels, _lock


def video_id(link):
    url = urlsplit(link.strip())
    host = url.netloc.lower()
    if url.scheme not in ("https", "http") or len(link) > 4096:
        raise ValueError("url")
    parts = url.path.strip("/").split("/")
    if host == "youtu.be" and len(parts) == 1:
        value = parts[0]
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if parts == ["watch"]:
            ids = parse_qs(url.query).get("v", [])
            value = ids[0] if len(ids) == 1 else ""
        elif len(parts) == 2 and parts[0] in ("shorts", "embed"):
            value = parts[1]
        else:
            raise ValueError("path")
    else:
        raise ValueError("host")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
        raise ValueError("id")
    return value


class PlayerPage(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # HTTP request paths contain one-time secrets. Never log them.
        pass

    def reply(self, status, body=b""):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        s = self.server
        if self.headers.get("Host") != s.host or self.path != s.path or s.opened:
            return self.reply(404)
        s.opened = True
        self.reply(200, s.page)

    def do_POST(self):
        s = self.server
        if (
            not s.opened
            or self.path != "/sample"
            or self.headers.get("Host") != s.host
            or self.headers.get("Origin") != "http://" + s.host
            or self.headers.get("X-DeskRelay") != s.key
            or self.headers.get("Content-Type") != "application/json"
        ):
            return self.reply(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024:
                raise ValueError("length")
            sample = json.loads(self.rfile.read(length))
            s.observe(sample)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
            failure("YouTube observation", error)
            s.close()
            return self.reply(400)
        self.reply(204)


class LinkPlayer(HTTPServer):
    """Expire on inactivity, reload, navigation or a broken sample sequence."""

    def __init__(self, track):
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", track):
            raise ValueError("id")
        self.channel = Channel()
        self.channel.link = True
        self.track = track
        self.path = "/" + secrets.token_urlsafe(32)
        self.key = secrets.token_urlsafe(32)
        self.opened = False
        self.sequence = 0
        self.deadline = time.monotonic() + 60
        text = tr(
            "Videoyu başlat ve DeskRelay’de Medya bölümünden YouTube · DeskRelay satırını seç."
        )
        error = tr("Video veya bağlantı kullanılamıyor. YouTube’da açıp sistem takibini dene.")
        self.page = (
            PAGE.replace("@LANG@", language())
            .replace("@HELP@", text)
            .replace("@ERROR@", error)
            .replace("@TRACK@", track)
            .replace("@KEY@", self.key)
        ).encode()
        super().__init__(("127.0.0.1", 0), PlayerPage, bind_and_activate=False)
        self.allow_reuse_address = False
        try:
            self.server_bind()
            self.server_activate()
        except OSError:
            self.server_close()
            raise
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = "http://" + self.host + self.path
        self.timeout = 0.3

    def start(self):
        with _lock:
            _channels[self] = self.channel
        threading.Thread(target=self.run, name="YouTube", daemon=True).start()

    def get_request(self):
        conn, address = super().get_request()
        conn.settimeout(2)
        return conn, address

    def handle_error(self, request, client_address):
        import sys

        failure("YouTube connection", sys.exc_info()[1])

    def run(self):
        try:
            while not self.channel.closed and time.monotonic() < self.deadline:
                self.handle_request()
        except OSError as error:
            failure("YouTube listener", error)
        finally:
            self.close()
            self.server_close()

    def close(self):
        self.channel.closed = True
        with _lock:
            _channels.pop(self, None)

    def observe(self, sample):
        if (
            self.channel.closed
            or not isinstance(sample, dict)
            or set(sample) != {"seq", "track", "event", "position", "duration", "rate"}
            or sample["track"] != self.track
            or sample["seq"] != self.sequence + 1
        ):
            raise ValueError("identity")
        if sample["event"] not in ("playing", "pause", "waiting", "ended", "lost"):
            raise ValueError("event")
        self.channel.receive(
            json.dumps(
                dict(
                    sample,
                    tab=0,
                    at=time.monotonic(),
                    title="YouTube · DeskRelay",
                    repeat=False,
                    playlist="",
                    index=0,
                    total=0,
                )
            ).encode()
        )
        self.sequence += 1
        self.deadline = time.monotonic() + 18
        if sample["event"] in ("ended", "lost"):
            self.close()


PAGE = """<!doctype html><html lang="@LANG@"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DeskRelay · YouTube</title>
<style>
body{margin:0;background:#121420;color:#f2f3ff;font:16px/1.6 system-ui}
main{width:min(94%,1200px);margin:3vh auto}strong{color:#c4b7ff}
iframe{display:block;width:100%;aspect-ratio:16/9;height:auto;border:0;min-height:200px}
</style><main><strong>DeskRelay · YouTube</strong><p id="status">@HELP@</p><div id="video"></div></main>
<script>
const statusBox=document.getElementById('status'), key='@KEY@', track='@TRACK@';
history.replaceState(null,'','/');
let player, seq=0, done=false, ready=false, chain=Promise.resolve();
function fail(){done=true;statusBox.textContent='@ERROR@'}
function report(event,position,duration,rate){
  if(done)return;
  const body=JSON.stringify({seq:++seq,track,event,position,duration,rate});
  if(event==='lost')fail();
  if(event==='ended'){done=true;statusBox.textContent='DeskRelay · YouTube ✓'}
  chain=chain.then(async()=>{
    const res=await fetch('/sample',{method:'POST',body,keepalive:true,
      headers:{'X-DeskRelay':key,'Content-Type':'application/json'}});
    if(!res.ok)throw Error();
  }).catch(fail);
}
function lost(){report('lost',0,0,1)}
function read(state){
  if(!ready||done)return;
  try{
    const duration=player.getDuration(), position=player.getCurrentTime();
    if(!duration && state!==0)return;
    if(new URL(player.getVideoUrl()).searchParams.get('v')!==track)return lost();
    const event=state===0?'ended':state===1?'playing':state===2?'pause':'waiting';
    if(state===0 && player.getPlayerState()!==0)return lost();
    report(event,Math.min(position,duration),duration,player.getPlaybackRate());
  }catch{lost()}
}
function onYouTubeIframeAPIReady(){
  player=new YT.Player('video',{videoId:track,playerVars:{origin:location.origin},
    events:{onReady:e=>{ready=true;read(e.target.getPlayerState())},
      onStateChange:e=>read(e.data),onError:lost}});
}
setInterval(()=>{if(!done && ready && player.getPlayerState()!==0)read(player.getPlayerState())},350);
setTimeout(()=>{if(!ready)lost()},30000);
addEventListener('pagehide',lost);
</script><script src="https://www.youtube.com/iframe_api" onerror="lost()"></script></html>"""
