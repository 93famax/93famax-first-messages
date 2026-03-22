import socket
import re
import json
import threading
import collections
import time
import os
from datetime import datetime
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler

# ─── CONFIG ───────────────────────────────────────────────────
OAUTH_TOKEN  = os.environ.get("TWITCH_TOKEN", "oauth:chjui1s9tbp9bclyle6j3bb8sryq21")
CHANNEL      = os.environ.get("TWITCH_CHANNEL", "93famax")
CONTEXT_SIZE = 10
PORT         = int(os.environ.get("PORT", 8080))
SAVE_FILE    = Path("/tmp/first_messages.json")

# ─── DONNÉES ──────────────────────────────────────────────────
known_users     = set()
first_messages  = []
pending_context = {}
chat_buffer     = collections.deque(maxlen=200)
lock            = threading.Lock()

def save():
    try:
        with lock:
            SAVE_FILE.write_text(json.dumps(first_messages, ensure_ascii=False, indent=2))
    except Exception as e:
        print(f"[Save] Erreur : {e}")

def load():
    global known_users, first_messages
    if SAVE_FILE.exists():
        try:
            data = json.loads(SAVE_FILE.read_text())
            first_messages = data
            known_users = {d['username'].lower() for d in data}
            print(f"[First] {len(first_messages)} premiers messages chargés")
        except Exception as e:
            print(f"[First] Erreur chargement : {e}")

def color_for_user(username):
    colors = ['#ff7f50','#9147ff','#60a5fa','#4ade80','#f472b6','#facc15',
              '#fb923c','#34d399','#c084fc','#a3e635','#ff3c00','#818cf8']
    return colors[sum(ord(c) for c in username) % len(colors)]

# ─── IRC READER ───────────────────────────────────────────────
def irc_reader():
    global known_users, first_messages, pending_context
    while True:
        try:
            print(f"[IRC] Connexion à #{CHANNEL}...")
            sock = socket.socket()
            sock.connect(("irc.chat.twitch.tv", 6667))
            sock.send(f"PASS {OAUTH_TOKEN}\r\n".encode())
            sock.send(f"NICK {CHANNEL}\r\n".encode())
            sock.send(f"CAP REQ :twitch.tv/tags\r\n".encode())
            sock.send(f"JOIN #{CHANNEL}\r\n".encode())
            sock.settimeout(300)
            print(f"[IRC] ✅ Connecté à #{CHANNEL}")

            buf = ""
            while True:
                data = sock.recv(4096).decode("utf-8", errors="ignore")
                if not data:
                    break
                buf += data
                lines = buf.split("\r\n")
                buf = lines[-1]

                for line in lines[:-1]:
                    if line.startswith("PING"):
                        sock.send("PONG :tmi.twitch.tv\r\n".encode())
                        continue
                    if "PRIVMSG" not in line:
                        continue

                    name_match  = re.search(r'display-name=([^;]+)', line)
                    color_match = re.search(r'color=(#[0-9A-Fa-f]{6})', line)
                    msg_match   = re.search(r'PRIVMSG #\w+ :(.+)', line)
                    if not name_match or not msg_match:
                        continue

                    username = name_match.group(1).strip()
                    color    = color_match.group(1) if color_match else color_for_user(username)
                    if not color or color == "#":
                        color = color_for_user(username)
                    text = msg_match.group(1).strip()
                    ts   = int(time.time() * 1000)

                    msg_obj = {"user": username, "color": color, "text": text, "timestamp": ts}
                    chat_buffer.append(msg_obj)

                    user_lower = username.lower()
                    with lock:
                        to_remove = []
                        for pu, pdata in pending_context.items():
                            if pdata['remaining'] > 0:
                                pdata['after'].append(msg_obj)
                                pdata['remaining'] -= 1
                                if pdata['remaining'] == 0:
                                    first_messages.append(pdata['entry'])
                                    to_remove.append(pu)
                                    print(f"[First] 💬 {pdata['entry']['username']} — \"{pdata['entry']['message'][:40]}\"")
                        for pu in to_remove:
                            del pending_context[pu]

                        if user_lower not in known_users:
                            known_users.add(user_lower)
                            before = [m for m in list(chat_buffer)[:-1]][-CONTEXT_SIZE:]
                            entry = {
                                "username":       username,
                                "color":          color,
                                "message":        text,
                                "timestamp":      ts,
                                "context_before": before,
                                "context_after":  []
                            }
                            pending_context[user_lower] = {
                                "entry":     entry,
                                "after":     entry["context_after"],
                                "remaining": CONTEXT_SIZE
                            }

                    if len(first_messages) % 10 == 0 and len(first_messages) > 0:
                        save()

        except Exception as e:
            print(f"[IRC] Déconnecté ({e}), reconnexion dans 5s...")
            time.sleep(5)

# ─── SERVEUR HTTP ─────────────────────────────────────────────
HTML_PAGE = open(Path(__file__).parent / "index.html", encoding="utf-8").read()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(HTML_PAGE.encode("utf-8"))

        elif self.path == "/first-messages":
            with lock:
                data = json.dumps(first_messages, ensure_ascii=False)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data.encode("utf-8"))

        elif self.path == "/stats":
            with lock:
                stats = {"total": len(first_messages), "known_users": len(known_users)}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(stats).encode())

        else:
            self.send_response(404)
            self.end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

    def log_message(self, format, *args):
        pass

# ─── AUTOSAVE ─────────────────────────────────────────────────
def autosave_loop():
    while True:
        time.sleep(60)
        if first_messages:
            save()

# ─── MAIN ─────────────────────────────────────────────────────
if __name__ == "__main__":
    print(f"[First] Démarrage — channel: #{CHANNEL} — port: {PORT}")
    load()

    threading.Thread(target=irc_reader, daemon=True).start()
    threading.Thread(target=autosave_loop, daemon=True).start()

    print(f"[First] Serveur sur http://0.0.0.0:{PORT}")
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
