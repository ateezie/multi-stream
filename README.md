# Multistream relay

OBS streams once to this PC. ffmpeg copies that stream, without re-encoding, to every enabled destination.

## 1. Install
- Python 3.8+ (python.org, tick "Add to PATH")
- ffmpeg: `winget install Gyan.FFmpeg`, then open a new terminal window

## 2. Configure keys
Copy `relay_config.example.json` to `relay_config.json` and paste in your stream keys. Set `enabled` to true or false for each destination. `relay_config.json` is gitignored, so never commit or share it.
- Twitch: Dashboard > Settings > Stream > Primary Stream Key
- Facebook: Live Producer > Streaming software > Stream key (needs RTMPS, already set)
- YouTube: Studio > Go live > Stream > Stream key (server is already set)
- Kick: Dashboard > Settings > Stream URL and Key (copy both the server and the key)
- Instagram: Live Producer on instagram.com (the server and key change every broadcast)
- TikTok: LIVE Center > Stream key (only on eligible accounts; the server and key change every session)

Instagram and TikTok are portrait apps. The relay sends your 1080p landscape stream unchanged, so viewers see it letterboxed.

## 3. Run
Double-click `start_relay.bat`. Leave the window open and the relay re-arms each time OBS stops. Press Ctrl+C to quit.

## 4. OBS settings
Settings > Stream: Service = Custom, Server = `rtmp://127.0.0.1:1935/live`, Stream Key = anything.
Output: keep your usual encoder, bitrate and 2s keyframe interval. That exact stream goes to every platform.

## 5. Upload bandwidth
Total upload is about your bitrate multiplied by the number of enabled destinations.
At 6000 kbps, 2 destinations need about 12 Mbps and 5 destinations need about 30 Mbps, plus about 25% headroom.
If a destination fails it shows FAILED and the others keep running.

## 6. Merged chat (Twitch, Kick, YouTube, Facebook)
Fill in the `chat` section of `relay_config.json` with your channel names, then double-click `start_chat.bat`.
Twitch, Kick and YouTube (your @handle) are read-only and need no login or API key. Leave any setting blank to skip that platform.
Facebook needs your Page ID and a Page access token with pages_read_engagement and pages_read_user_content
(Graph API Explorer > your app > Get Page Access Token). Explorer tokens expire within hours; extend it in the
Access Token Debugger for a long-lived one. The token is a password: it stays in relay_config.json and is never printed.
Comments appear once the Page is live. Without Meta app review, commenter names may show as "Viewer".
