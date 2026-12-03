"""Merged Twitch + Kick chat in one console window. Read-only, anonymous, standard library only."""
import base64
import json
import os
import queue
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

CONFIG = Path(__file__).with_name("relay_config.json")
KICK_FALLBACK = ("34bf7a0ff419a2a775b9", "us2")  # Kick rotates this; kick_pusher() fetches the live one
COLORS = {"Twitch": "\033[95m", "Kick": "\033[92m", "Facebook": "\033[94m", "YouTube": "\033[93m", "!": "\033[91m"}
GRAPH = "https://graph.facebook.com"
FB_STREAM = "https://streaming-graph.facebook.com"
SECRETS = []  # masked out of everything printed
out = queue.Queue()


def tls(host, port):
    return ssl.create_default_context().wrap_socket(socket.create_connection((host, port), timeout=30), server_hostname=host)


def forever(name, fn, *args):
    """Run a chat reader, reconnecting on any error."""
    while True:
        try:
            fn(*args)
        except Exception as e:
            out.put(("!", name, f"disconnected ({e}), reconnecting in 5s"))
        time.sleep(5)


# ---- Twitch: anonymous IRC over TLS ----
def parse_irc(line):
    """'@tags :user!user@host PRIVMSG #chan :text' -> (display_name, text) or None."""
    tags = {}
    if line.startswith("@"):
        raw, line = line[1:].split(" ", 1)
        tags = dict(t.split("=", 1) for t in raw.split(";") if "=" in t)
    parts = line.split(" ", 3)
    if len(parts) < 4 or parts[1] != "PRIVMSG":
        return None
    return tags.get("display-name") or parts[0][1:].split("!")[0], parts[3][1:]


def twitch(channel):
    s = tls("irc.chat.twitch.tv", 6697)
    s.settimeout(360)  # Twitch PINGs about every 5 min
    s.sendall(f"CAP REQ :twitch.tv/tags\r\nNICK justinfan{int(time.time()) % 100000}\r\nJOIN #{channel.lower()}\r\n".encode())
    out.put(("!", "Twitch", f"joined #{channel}"))
    buf = b""
    while True:
        data = s.recv(4096)
        if not data:
            raise ConnectionError("closed by server")
        buf += data
        *lines, buf = buf.split(b"\r\n")
        for raw in lines:
            line = raw.decode("utf-8", "replace")
            if line.startswith("PING"):
                s.sendall(line.replace("PING", "PONG", 1).encode() + b"\r\n")
            elif msg := parse_irc(line):
                out.put(("Twitch", *msg))


# ---- Kick: Pusher websocket (minimal RFC 6455 client) ----
def ws_connect(host, path):
    s = tls(host, 443)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        resp += s.recv(1)
    if b" 101 " not in resp.split(b"\r\n")[0]:
        raise ConnectionError(resp.split(b"\r\n")[0].decode())
    return s


def ws_send(s, text, opcode=1):
    data, mask = text.encode(), os.urandom(4)
    n = len(data)
    head = struct.pack("!BB", 0x80 | opcode, 0x80 | n) if n < 126 else struct.pack("!BBH", 0x80 | opcode, 0xFE, n)
    s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed by server")
        buf += chunk
    return buf


def ws_recv(s):
    """Return the next text message, answering pings. Server frames are unmasked."""
    msg = b""
    while True:
        b1, b2 = recv_exact(s, 2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack("!H", recv_exact(s, 2))[0]
        elif n == 127:
            n = struct.unpack("!Q", recv_exact(s, 8))[0]
        payload = recv_exact(s, n)
        op = b1 & 0x0F
        if op == 8:
            raise ConnectionError("closed by server")
        if op == 9:
            ws_send(s, payload.decode("latin-1"), opcode=10)
        elif op in (0, 1):
            msg += payload
            if b1 & 0x80:
                return msg.decode("utf-8", "replace")


def get_json(url, body=None):
    req = urllib.request.Request(url, data=body and json.dumps(body).encode(), headers={
        "User-Agent": "Mozilla/5.0", "Accept": "application/json", "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())


def kick_pusher():
    """Ask Kick for its current Pusher app key and cluster (the same call kick.com makes)."""
    try:
        body = {"client": {"id": str(uuid.uuid4()), "type": "web"},
                "capabilities": {"accepted_providers": [{"provider": "pusher"}]}}
        creds = get_json("https://web.kick.com/api/v1/realtime/connection", body)["data"]["connections"][0]["credentials"]
        key, cluster = creds["app_key"], creds["cluster"]
    except Exception:
        key, cluster = KICK_FALLBACK
    return f"ws-{cluster}.pusher.com", f"/app/{key}?protocol=7&client=js&version=8.4.0&flash=false"


def kick_chatroom_id(channel):
    slug = channel.lower().replace("_", "-")  # Kick slugs use hyphens
    return get_json(f"https://kick.com/api/v2/channels/{slug}")["chatroom"]["id"]


def kick(channel, chatroom_id=None):
    room = chatroom_id or kick_chatroom_id(channel)
    s = ws_connect(*kick_pusher())
    s.settimeout(150)  # Pusher activity timeout is 120s
    ws_send(s, json.dumps({"event": "pusher:subscribe", "data": {"auth": "", "channel": f"chatrooms.{room}.v2"}}))
    while True:
        ev = json.loads(ws_recv(s))
        name = ev.get("event", "")
        if name == "pusher:ping":
            ws_send(s, json.dumps({"event": "pusher:pong", "data": {}}))
        elif name == "pusher_internal:subscription_succeeded":
            out.put(("!", "Kick", f"joined {channel} (chatroom {room})"))
        elif name == "pusher:error":
            raise ConnectionError(ev.get("data"))
        elif name == "App\\Events\\ChatMessageEvent":
            d = json.loads(ev["data"])
            out.put(("Kick", d["sender"]["username"], re.sub(r"\[emote:\d+:([^\]]+)\]", r":\1:", d["content"])))


# ---- Facebook: Graph API live video + server-sent events ----
def parse_sse(lines):
    """Yield the JSON object from each 'data:' event; ':' lines are keep-alive pings."""
    data = []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n") if isinstance(raw, bytes) else raw.rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].strip())
        elif not line and data:
            yield json.loads("".join(data))
            data = []


def fb_get(url):
    try:
        return urllib.request.urlopen(url, timeout=120)
    except urllib.error.HTTPError as e:  # surface Graph's reason (expired token, missing permission)
        try:
            msg = json.loads(e.read())["error"]["message"]
        except Exception:
            msg = str(e)
        raise ConnectionError(f"Graph API {e.code}: {msg}") from None


def facebook(page_id, token):
    q = urllib.parse.urlencode
    lives = json.loads(fb_get(f"{GRAPH}/{page_id}/live_videos?" + q(
        {"broadcast_status": '["LIVE"]', "fields": "id,title", "access_token": token})).read())["data"]
    if not lives:
        out.put(("!", "Facebook", "page is not live, checking again in 30s"))
        time.sleep(25)  # forever() adds 5s
        return
    video = lives[0]["id"]
    out.put(("!", "Facebook", f"joined live video {video}"))
    resp = fb_get(f"{FB_STREAM}/{video}/live_comments?" + q(
        {"access_token": token, "comment_rate": "one_hundred_per_second", "fields": "from{name},message"}))
    for c in parse_sse(resp):
        out.put(("Facebook", (c.get("from") or {}).get("name", "Viewer"), c.get("message", "")))
    raise ConnectionError("live video ended or stream closed")


# ---- YouTube: the web player's live chat endpoint (no API key, no quota) ----
YT_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130 Safari/537.36", "Accept-Language": "en-US,en;q=0.9", "Cookie": "CONSENT=YES+1"}


def yt_fetch(url, body=None):
    headers = dict(YT_HEADERS, **({"Content-Type": "application/json"} if body else {}))
    data = json.dumps(body).encode() if body else None
    return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=15).read().decode(
        "utf-8", "replace")


def yt_messages(actions):
    """Pull (author, text) out of get_live_chat actions; skips joins, stickers and system rows."""
    for a in actions:
        item = a.get("addChatItemAction", {}).get("item", {})
        m = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
        if m:
            text = "".join(r.get("text") or (r.get("emoji", {}).get("shortcuts") or [""])[0]
                           for r in m.get("message", {}).get("runs", []))
            if "purchaseAmountText" in m:
                text = f"[{m['purchaseAmountText']['simpleText']}] {text}"
            yield m.get("authorName", {}).get("simpleText", "Viewer"), text


def youtube(channel):
    handle = channel if channel.startswith(("@", "channel/")) else "@" + channel
    page = yt_fetch(f"https://www.youtube.com/{handle}/live")
    vid = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"', page)
    if not vid or '"isLiveNow":true' not in page:
        out.put(("!", "YouTube", "channel is not live, checking again in 30s"))
        time.sleep(25)  # forever() adds 5s
        return
    chat = yt_fetch(f"https://www.youtube.com/live_chat?is_popout=1&v={vid.group(1)}")
    version = re.search(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"', chat).group(1)
    cont = re.search(r'"continuation":"([^"]+)"', chat).group(1)
    out.put(("!", "YouTube", f"joined live video {vid.group(1)}"))
    while True:
        resp = json.loads(yt_fetch("https://www.youtube.com/youtubei/v1/live_chat/get_live_chat?prettyPrint=false", {
            "context": {"client": {"clientName": "WEB", "clientVersion": version}}, "continuation": cont}))
        lc = resp.get("continuationContents", {}).get("liveChatContinuation")
        if not lc or not lc.get("continuations"):
            raise ConnectionError("live chat ended")
        for author, text in yt_messages(lc.get("actions", [])):
            out.put(("YouTube", author, text))
        nxt = next(iter(lc["continuations"][0].values()))
        cont = nxt["continuation"]
        time.sleep(min(max(nxt.get("timeoutMs", 3000), 1000), 10000) / 1000)


def main():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8")).get("chat", {}) if CONFIG.exists() else {}
    if not any(cfg.get(k) for k in ("twitch_channel", "kick_channel", "facebook_page_id", "youtube_channel")):
        sys.exit('Add a "chat" section to relay_config.json (see relay_config.example.json).')
    fb_id, fb_token = cfg.get("facebook_page_id"), cfg.get("facebook_page_token", "")
    if fb_id and (not fb_token or "YOUR_" in fb_token):
        sys.exit("facebook_page_id is set but facebook_page_token is missing.")
    os.system("")  # turns on ANSI colors in the Windows console
    if cfg.get("twitch_channel"):
        threading.Thread(target=forever, args=("Twitch", twitch, cfg["twitch_channel"]), daemon=True).start()
    if cfg.get("kick_channel"):
        threading.Thread(target=forever, args=("Kick", kick, cfg["kick_channel"], cfg.get("kick_chatroom_id")),
                         daemon=True).start()
    if fb_id:
        SECRETS.append(fb_token)
        threading.Thread(target=forever, args=("Facebook", facebook, fb_id, fb_token), daemon=True).start()
    if cfg.get("youtube_channel"):
        threading.Thread(target=forever, args=("YouTube", youtube, cfg["youtube_channel"]), daemon=True).start()
    print("Merged chat. Ctrl+C to quit.\n")
    try:
        while True:
            src, user, text = out.get()
            for secret in SECRETS:
                text = text.replace(secret, "****")
            stamp = time.strftime("%H:%M")
            if src == "!":
                print(f"{COLORS['!']}{stamp} * {user}: {text}\033[0m", flush=True)
            else:
                print(f"{stamp} {COLORS[src]}[{src}] {user}\033[0m: {text}", flush=True)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    assert parse_irc("@display-name=Bob;color= :bob!bob@bob.tmi.twitch.tv PRIVMSG #x :hi : there") == ("Bob", "hi : there")
    assert parse_irc(":tmi.twitch.tv 001 justinfan1 :Welcome") is None
    assert list(yt_messages([{"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {
        "authorName": {"simpleText": "Ann"}, "message": {"runs": [{"text": "hi "}, {"emoji": {"shortcuts": [":wave:"]}}]}}}}},
        {"addLiveChatTickerItemAction": {}}])) == [("Ann", "hi :wave:")]
    assert list(parse_sse([": ping\n", 'data: {"message": "hi"}\n', "\n", ": ping\n"])) == [{"message": "hi"}]
    main()
