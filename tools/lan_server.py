#!/usr/bin/env python3
"""Small, dependency-free LAN host for four-phone Hokm rooms."""
from __future__ import annotations

import argparse
import json
import mimetypes
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1] / "www"
ROOMS: dict[str, dict] = {}
LOBBIES: dict[str, dict] = {}
LOCK = threading.RLock()
ROOM_TTL = 60 * 60
WAITING_TTL = ROOM_TTL
LOBBY_GAMES = {"backgammon": 2, "chess": 2, "hokm": 4, "ludo": 4, "snakes": 4, "pantomime": 4}
IRANIAN_BOT_NAMES = ["آرش", "کیان", "نیما", "سارا", "نازنین", "رها", "بهار", "سپهر",
                     "آوا", "پارسا", "مریم", "امیر", "یاسمین", "کاوه", "ترانه", "پویا",
                     "لیلا", "رامین", "مهسا", "کوروش", "الناز", "فرهاد", "پرستو", "شایان"]


def rank(card: int) -> int:
    return card >> 2


def suit(card: int) -> int:
    return card & 3


def power(card: int) -> int:
    return (rank(card) + 12) % 13


def team(seat: int) -> int:
    return seat & 1


def shuffled() -> list[int]:
    deck = list(range(52))
    secrets.SystemRandom().shuffle(deck)
    return deck


def bump(room: dict) -> None:
    room["version"] += 1
    room["touched"] = time.time()


def reap_rooms() -> None:
    while True:
        time.sleep(60)
        now = time.time()
        with LOCK:
            expired = [code for code, room in ROOMS.items()
                       if now - room["touched"] > (WAITING_TTL if room["status"] == "waiting" else ROOM_TTL)]
            for code in expired:
                del ROOMS[code]


def new_hand(game: dict) -> None:
    deck = shuffled()
    game.update({"hands": [[], [], [], []], "rest": deck[5:], "trump": -1,
                 "trick": [], "last_trick": [], "tricks": [0, 0], "played": [],
                 "phase": "trump", "last_hand": None})
    game["hands"][game["hakem"]] = deck[:5]
    game["turn"] = game["hakem"]
    game["hand_no"] += 1


def new_match(target: int) -> dict:
    first = shuffled()
    hakem = next((i % 4 for i, c in enumerate(first) if rank(c) == 0), 0)
    game = {"target": target, "score": [0, 0], "hakem": hakem, "hand_no": 0, "done": False}
    new_hand(game)
    return game


def deal_after_trump(game: dict, trump: int) -> None:
    game["trump"] = trump
    cards, at = game["rest"], 0
    for offset in range(1, 4):
        player = (game["hakem"] + offset) % 4
        game["hands"][player].extend(cards[at:at + 5])
        at += 5
    for _ in range(2):
        for offset in range(4):
            player = (game["hakem"] + offset) % 4
            game["hands"][player].extend(cards[at:at + 4])
            at += 4
    game["rest"] = []
    for hand in game["hands"]:
        hand.sort(key=lambda c: ((0, 1, 3, 2).index(suit(c)), -power(c)))
    game["phase"] = "play"


def legal(game: dict, player: int) -> list[int]:
    hand = game["hands"][player]
    if game["phase"] != "play" or game["turn"] != player:
        return []
    if not game["trick"]:
        return hand[:]
    lead_suit = suit(game["trick"][0]["card"])
    following = [c for c in hand if suit(c) == lead_suit]
    return following or hand[:]


def trick_winner(trick: list[dict], trump: int) -> dict:
    led = suit(trick[0]["card"])
    best = trick[0]
    for item in trick[1:]:
        c, b = item["card"], best["card"]
        c_trump, b_trump = suit(c) == trump, suit(b) == trump
        if c_trump and not b_trump:
            best = item
        elif c_trump == b_trump and suit(c) == suit(b) and power(c) > power(b):
            best = item
        elif not c_trump and not b_trump and suit(c) == led and suit(b) != led:
            best = item
    return best


def play_card(game: dict, player: int, card: int) -> None:
    allowed = legal(game, player)
    if card not in allowed:
        raise ValueError("این کارت در این نوبت مجاز نیست.")
    game["hands"][player].remove(card)
    game["trick"].append({"seat": player, "card": card})
    game["played"].append(card)
    if len(game["trick"]) < 4:
        game["turn"] = (player + 1) % 4
        return
    winner = trick_winner(game["trick"], game["trump"])
    game["tricks"][team(winner["seat"])] += 1
    game["last_trick"] = game["trick"][:]
    game["trick"] = []
    game["turn"] = winner["seat"]
    winning_team = 0 if game["tricks"][0] >= 7 else (1 if game["tricks"][1] >= 7 else -1)
    if winning_team < 0:
        return
    lost = game["tricks"][1 - winning_team]
    hakem_team = team(game["hakem"])
    points = 1 if lost else (3 if hakem_team != winning_team else 2)
    game["score"][winning_team] += points
    game["last_hand"] = {"team": winning_team, "points": points,
                         "tricks": game["tricks"][:], "kot": not lost,
                         "hakem_kot": not lost and hakem_team != winning_team}
    if hakem_team != winning_team:
        game["hakem"] = (game["hakem"] + 1) % 4
    if game["score"][winning_team] >= game["target"]:
        game["phase"] = "done"
        game["done"] = True
    else:
        game["phase"] = "handover"


def bot_card(game: dict, seat: int) -> int:
    """Choose a legal, low-risk card for a bot seat."""
    options = legal(game, seat)
    if not options:
        raise ValueError("No legal card for bot turn.")
    if not game["trick"]:
        non_trumps = [card for card in options if suit(card) != game["trump"]]
        return min(non_trumps or options, key=lambda card: (power(card), suit(card)))

    best = trick_winner(game["trick"], game["trump"])
    if team(best["seat"]) == team(seat):
        return min(options, key=lambda card: (power(card), suit(card)))
    winning = [card for card in options
               if trick_winner(game["trick"] + [{"seat": seat, "card": card}], game["trump"])["seat"] == seat]
    return min(winning or options, key=lambda card: (power(card), suit(card)))


def run_room_bots(room: dict) -> None:
    """Resolve bot turns until a human needs to act."""
    game = room.get("game")
    while game and room["status"] == "playing" and not game["done"]:
        if game["phase"] == "trump":
            seat = game["hakem"]
            player = room["players"][seat]
            if not player or not player.get("bot"):
                return
            hand = game["hands"][seat]
            counts = [sum(1 for card in hand if suit(card) == s) for s in range(4)]
            high = [sum(1 for card in hand if suit(card) == s and power(card) >= 9) for s in range(4)]
            trump = max(range(4), key=lambda s: (counts[s], high[s], -s))
            deal_after_trump(game, trump)
            continue
        if game["phase"] != "play":
            return
        seat = game["turn"]
        player = room["players"][seat]
        if not player or not player.get("bot"):
            return
        play_card(game, seat, bot_card(game, seat))
        if game["done"]:
            room["status"] = "done"


def room_public(room: dict, token: str) -> dict:
    seat = next((i for i, p in enumerate(room["players"]) if p and p.get("token") == token), -1)
    if seat < 0:
        raise PermissionError("نشست این بازیکن معتبر نیست.")
    now = time.time()
    room["players"][seat]["seen"] = now
    room["players"][seat]["online"] = True
    room["touched"] = now
    game = room["game"]
    public_game = None
    if game:
        public_game = {k: game[k] for k in ("target", "score", "hakem", "hand_no", "done", "trump",
                       "trick", "last_trick", "tricks", "phase", "last_hand", "turn")}
        public_game["hand"] = game["hands"][seat][:] if game["phase"] != "trump" or game["hakem"] == seat else []
        public_game["legal"] = legal(game, seat)
    return {"code": room["code"], "host": room["host"], "status": room["status"],
            "version": room["version"], "seat": seat,
            "players": [{"seat": i, "name": p["name"], "bot": bool(p.get("bot")),
                         "online": bool(p.get("bot")) or now - p["seen"] < 10}
                        if p else {"seat": i, "name": "", "online": False}
                        for i, p in enumerate(room["players"])],
            "game": public_game, "settings": room.get("settings", {})}


PANTOMIME_WORDS = {
    "nature": ["پنگوئن", "زرافه", "باران", "گردباد", "پروانه", "جوجه‌تیغی", "دارکوب", "لاک‌پشت", "عنکبوت", "آتشفشان", "رعد و برق", "طاووس"],
    "life": ["عکاسی", "نانوا", "ماهیگیری", "فضانورد", "دوچرخه‌سواری", "مسواک زدن", "آشپزی", "آتش‌نشان", "نقاشی", "چتربازی", "پیانو زدن", "خیاطی"],
}


def pantomime_view(lobby, seat, now):
    game = lobby["pantomime"]
    if game["ends"] and now >= game["ends"]:
        game["ends"] = 0
        game["turn"] += 1
        lobby["version"] += 1
    actors = game["actors"]
    done = game["turn"] >= len(actors) * 3
    actor = actors[game["turn"] % len(actors)]
    return {"actor": actor, "round": min(3, 1 + game["turn"] // len(actors)),
            "done": done, "scores": game["scores"], "seconds": max(0, int(game["ends"] - now + .999)),
            "word": game["word"] if seat == actor and game["ends"] else ""}


def pantomime_word(lobby):
    game = lobby["pantomime"]
    if not game["deck"]:
        theme = lobby["settings"].get("setup")
        game["deck"] = list(PANTOMIME_WORDS.get(theme, sum(PANTOMIME_WORDS.values(), [])))
        secrets.SystemRandom().shuffle(game["deck"])
    game["word"] = game["deck"].pop()


def lobby_public(lobby: dict, token: str) -> dict:
    seat = next((i for i, p in enumerate(lobby["players"])
                 if p and p.get("token") == token and not p.get("bot")), -1)
    if seat < 0:
        raise PermissionError("نشست این بازیکن معتبر نیست.")
    now = time.time()
    lobby["players"][seat]["seen"] = now
    lobby["touched"] = now
    return {
        "code": lobby["code"], "game": lobby["game"], "capacity": lobby["capacity"],
        "host": lobby["host"], "seat": seat, "status": lobby["status"],
        **({"pantomime": pantomime_view(lobby, seat, now)} if "pantomime" in lobby else {}),
        "version": lobby["version"], "settings": lobby["settings"],
        "players": [
            {"seat": i, "name": p.get("name", "ربات"), "bot": bool(p.get("bot")),
             "ready": bool(p.get("ready")), "online": bool(p.get("bot")) or now - p.get("seen", 0) < 12}
            if p else {"seat": i, "name": "", "bot": False, "ready": False, "online": False}
            for i, p in enumerate(lobby["players"])
        ]
    }


def new_code(existing: dict[str, dict]) -> str:
    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
    while code in existing:
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
    return code


def qr_matrix(text: str) -> list[list[bool]]:
    """Encode one short LAN URL as QR version 4-L, using byte mode and mask 0."""
    data = text.encode("utf-8")
    if len(data) > 78:
        raise ValueError("نشانی اتاق برای کد QR بیش از اندازه طولانی است.")
    bits: list[int] = []
    def push(value: int, width: int) -> None:
        bits.extend((value >> i) & 1 for i in range(width - 1, -1, -1))
    push(4, 4)  # byte mode
    push(len(data), 8)
    for byte in data:
        push(byte, 8)
    bits.extend([0] * min(4, 640 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    words = [sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < 80:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    def mul(x: int, y: int) -> int:
        z = 0
        for _ in range(8):
            if y & 1:
                z ^= x
            y >>= 1
            x <<= 1
            if x & 0x100:
                x ^= 0x11D
        return z
    gen = [1]
    root = 1
    for _ in range(20):
        nxt = [0] * (len(gen) + 1)
        for i, c in enumerate(gen):
            nxt[i] ^= c
            nxt[i + 1] ^= mul(c, root)
        gen = nxt
        root = mul(root, 2)
    rem = words + [0] * 20
    for i in range(80):
        factor = rem[i]
        if factor:
            for j, c in enumerate(gen):
                rem[i + j] ^= mul(c, factor)
    payload = words + rem[80:]
    size = 33
    matrix: list[list[bool | None]] = [[None] * size for _ in range(size)]
    def put(x: int, y: int, value: bool) -> None:
        if 0 <= x < size and 0 <= y < size:
            matrix[y][x] = value
    def finder(cx: int, cy: int) -> None:
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                x, y = cx + dx, cy + dy
                if not (0 <= x < size and 0 <= y < size):
                    continue
                dist = max(abs(dx - 3), abs(dy - 3))
                put(x, y, dist not in (2, 4))
    finder(0, 0); finder(size - 7, 0); finder(0, size - 7)
    for cy, cx in ((26, 26),):
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    for i in range(8, size - 8):
        if matrix[6][i] is None: put(i, 6, i % 2 == 0)
        if matrix[i][6] is None: put(6, i, i % 2 == 0)
    # reserve and write both copies of the format information (L, mask 0)
    value = 0b01000
    remf = value
    for _ in range(10):
        remf = (remf << 1) ^ (0x537 if remf & 0x200 else 0)
    fmt = ((value << 10) | remf) ^ 0x5412
    for i in range(15):
        bit = bool((fmt >> i) & 1)
        if i < 6: put(8, i, bit)
        elif i < 8: put(8, i + 1, bit)
        elif i == 8: put(7, 8, bit)
        else: put(14 - i, 8, bit)
        if i < 8: put(size - i - 1, 8, bit)
        else: put(8, size - 15 + i, bit)
    put(8, size - 8, True)
    idx = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right -= 1
        for vert in range(size):
            y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
            for dx in range(2):
                x = right - dx
                if matrix[y][x] is not None:
                    continue
                bit = ((payload[idx >> 3] >> (7 - (idx & 7))) & 1) if idx < len(payload) * 8 else 0
                idx += 1
                if (x + y) % 2 == 0:
                    bit ^= 1
                matrix[y][x] = bool(bit)
        right -= 2
    return [[bool(cell) for cell in row] for row in matrix]


def qr_svg(text: str) -> bytes:
    matrix = qr_matrix(text)
    quiet, size = 4, len(matrix)
    path = "".join(f"M{x + quiet} {y + quiet}h1v1h-1z"
                   for y, row in enumerate(matrix) for x, on in enumerate(row) if on)
    edge = size + 2 * quiet
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {edge} {edge}" role="img" aria-label="QR">'
            f'<rect width="{edge}" height="{edge}" fill="white"/><path d="{path}" fill="#171717"/></svg>').encode()


class Handler(BaseHTTPRequestHandler):
    server_version = "ChoganLAN/1"

    def log_message(self, _format: str, *args) -> None:
        # Request URLs include room tokens. Never put them in console logs.
        return

    def send_json(self, status: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        if parts.path == "/api/lobby":
            query = parse_qs(parts.query)
            code, token = query.get("code", [""])[0].upper(), query.get("token", [""])[0]
            with LOCK:
                lobby = LOBBIES.get(code)
                if not lobby:
                    self.send_json(404, {"error": "تالار پیدا نشد یا بسته شده است."})
                    return
                try:
                    self.send_json(200, lobby_public(lobby, token))
                except PermissionError as exc:
                    self.send_json(403, {"error": str(exc)})
            return
        if parts.path == "/api/qr.svg":
            try:
                text = parse_qs(parts.query).get("text", [""])[0]
                data = qr_svg(text)
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ValueError, IndexError) as exc:
                self.send_json(400, {"error": str(exc)})
            return
        if parts.path == "/api/room":
            query = parse_qs(parts.query)
            code, token = query.get("code", [""])[0].upper(), query.get("token", [""])[0]
            with LOCK:
                room = ROOMS.get(code)
                if not room:
                    self.send_json(404, {"error": "اتاق پیدا نشد یا بسته شده است."})
                    return
                try:
                    state = room_public(room, token)
                    self.send_json(200, state)
                except PermissionError as exc:
                    self.send_json(403, {"error": str(exc)})
            return
        if parts.path == "/api/health":
            self.send_json(200, {"ok": True, "service": "Chogan LAN Hokm"})
            return
        if parts.path == "/api/info":
            origin = self.server.public_url or f"http://{lan_ip()}:{self.server.server_address[1]}"
            self.send_json(200, {"origin": origin.rstrip("/"),
                                 "join_base": origin.rstrip("/") + "/games/hokm/index.html?room="})
            return
        root = Path(self.server.directory).resolve()
        path = (root / unquote(parts.path).lstrip("/")).resolve()
        if path.is_dir():
            path = path / "index.html"
        try:
            path.relative_to(root)
            data = path.read_bytes()
        except (ValueError, OSError):
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype in ("text/html", "text/css", "application/javascript", "text/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store" if path.name == "games.json" else "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        route = urlsplit(self.path).path
        if route not in ("/api/room", "/api/lobby"):
            self.send_json(404, {"error": "نشانی پیدا نشد."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 8192:
                raise ValueError("درخواست نامعتبر است.")
            body = json.loads(self.rfile.read(length))
            action = body.get("action")
            name = " ".join(str(body.get("name", "بازیکن")).split())[:20] or "بازیکن"
            with LOCK:
                now = time.time()
                expired = [code for code, value in ROOMS.items()
                           if now - value["touched"] > (WAITING_TTL if value["status"] == "waiting" else ROOM_TTL)]
                for old in expired:
                    del ROOMS[old]
                old_lobbies = [code for code, value in LOBBIES.items()
                               if now - value["touched"] > (WAITING_TTL if value["status"] == "waiting" else ROOM_TTL)]
                for old in old_lobbies:
                    del LOBBIES[old]
                if route == "/api/lobby":
                    if action == "create":
                        game_id = str(body.get("game", ""))
                        if game_id not in LOBBY_GAMES:
                            raise ValueError("این بازی در فهرست بازی‌های تالار نیست.")
                        code = new_code(LOBBIES)
                        token = secrets.token_urlsafe(24)
                        capacity = LOBBY_GAMES[game_id]
                        settings = body.get("settings", {})
                        if not isinstance(settings, dict):
                            settings = {}
                        lobby = {"code": code, "game": game_id, "capacity": capacity, "host": 0,
                                 "players": [None] * capacity, "status": "waiting", "version": 1,
                                 "settings": settings, "created": now, "touched": now}
                        lobby["players"][0] = {"token": token, "name": name, "ready": False,
                                               "seen": now, "bot": False}
                        LOBBIES[code] = lobby
                        self.send_json(201, {"token": token, "lobby": lobby_public(lobby, token)})
                        return
                    code = str(body.get("code", "")).upper()
                    lobby = LOBBIES.get(code)
                    if not lobby:
                        self.send_json(404, {"error": "تالار پیدا نشد یا بسته شده است."})
                        return
                    if action == "join":
                        token = str(body.get("token", ""))
                        seat = next((i for i, p in enumerate(lobby["players"])
                                     if p and p.get("token") == token and not p.get("bot")), -1) if token else -1
                        if seat < 0:
                            if lobby["status"] != "waiting":
                                raise ValueError("بازی آغاز شده است.")
                            seat = next((i for i, p in enumerate(lobby["players"]) if p is None), -1)
                            if seat < 0:
                                self.send_json(409, {"error": "همه‌ی جایگاه‌های این تالار پر است."})
                                return
                            token = secrets.token_urlsafe(24)
                            lobby["players"][seat] = {"token": token, "name": name, "ready": False,
                                                       "seen": now, "bot": False}
                            lobby["version"] += 1
                        else:
                            lobby["players"][seat].update({"name": name, "seen": now})
                        lobby["touched"] = now
                        self.send_json(200, {"token": token, "lobby": lobby_public(lobby, token)})
                        return
                    token = str(body.get("token", ""))
                    seat = next((i for i, p in enumerate(lobby["players"])
                                 if p and p.get("token") == token and not p.get("bot")), -1)
                    if seat < 0:
                        self.send_json(403, {"error": "نشست این بازیکن معتبر نیست."})
                        return
                    player = lobby["players"][seat]
                    player["seen"] = now
                    lobby["touched"] = now
                    if action == "mime":
                        if "pantomime" not in lobby:
                            raise ValueError("بازی آغاز نشده است.")
                        view = pantomime_view(lobby, seat, now)
                        if view["done"] or view["actor"] != seat or body.get("version") != lobby["version"]:
                            raise ValueError("نوبت تغییر کرده است.")
                        game = lobby["pantomime"]
                        move = body.get("move")
                        if not game["ends"] and move == "begin":
                            game["ends"] = now + 60
                        elif game["ends"] and move in ("correct", "skip"):
                            if move == "correct":
                                game["scores"][game["turn"] % len(game["actors"]) % 2] += 1
                        else:
                            raise ValueError("حرکت نامعتبر است.")
                        pantomime_word(lobby)
                    elif action == "ready":
                        player["ready"] = bool(body.get("ready"))
                    elif action == "bot":
                        if lobby["game"] == "pantomime":
                            raise ValueError("پانتومیم با بازیکنان انسانی اجرا می‌شود.")
                        if seat != lobby["host"]:
                            raise PermissionError("فقط میزبان می‌تواند ربات اضافه کند.")
                        empty = next((i for i, p in enumerate(lobby["players"]) if p is None), -1)
                        if empty < 0:
                            raise ValueError("جای خالی برای ربات نداریم.")
                        lobby["players"][empty] = {"name": str(body.get("name", "ربات"))[:20],
                                                  "ready": True, "seen": now, "bot": True}
                    elif action == "settings":
                        if seat != lobby["host"]:
                            raise PermissionError("فقط میزبان می‌تواند تنظیمات بازی را عوض کند.")
                        value = str(body.get("setup", "standard"))[:24]
                        lobby["settings"] = {"setup": value}
                    elif action == "start":
                        if seat != lobby["host"]:
                            raise PermissionError("فقط میزبان می‌تواند بازی را شروع کند.")
                        humans = [p for p in lobby["players"] if p and not p.get("bot")]
                        if lobby["status"] != "waiting" or not humans or not all(p.get("ready") for p in humans):
                            raise ValueError("همه‌ی بازیکنان حاضر باید آماده باشند.")
                        if lobby["game"] == "pantomime":
                            if len(humans) < 2:
                                raise ValueError("حداقل دو بازیکن لازم است.")
                            lobby["pantomime"] = {"turn": 0, "actors": [i for i,p in enumerate(lobby["players"]) if p],
                                                 "scores": [0, 0], "deck": [], "ends": 0, "word": ""}
                        elif any(p is None for p in lobby["players"]):
                            raise ValueError("برای هر جای خالی یک بازیکن یا ربات اضافه کن.")
                        lobby["status"] = "playing"
                    elif action == "leave":
                        lobby["players"][seat] = None
                        if seat == lobby["host"]:
                            lobby["host"] = next((i for i, p in enumerate(lobby["players"])
                                                  if p and not p.get("bot")), 0)
                    else:
                        raise ValueError("این کار در تالار پشتیبانی نمی‌شود.")
                    lobby["version"] += 1
                    if action == "leave":
                        self.send_json(200, {"ok": True})
                    else:
                        self.send_json(200, {"lobby": lobby_public(lobby, token)})
                    return
                if action == "create":
                    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
                    while code in ROOMS:
                        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
                    token = secrets.token_urlsafe(24)
                    now = time.time()
                    requested_bots = body.get("bots", [])
                    if not isinstance(requested_bots, list):
                        raise ValueError("Bot seats must be a list.")
                    players = [None] * 4
                    players[0] = {"token": token, "name": name, "seen": now, "online": True, "bot": False}
                    used_names = {name.casefold()}
                    used_seats = set()
                    for entry in requested_bots:
                        if not isinstance(entry, dict):
                            raise ValueError("Invalid bot seat.")
                        bot_seat = int(entry.get("seat", -1))
                        if bot_seat < 1 or bot_seat > 3 or bot_seat in used_seats:
                            raise ValueError("Bot seat must be a unique seat from 2 to 4.")
                        bot_name = " ".join(str(entry.get("name", "")).split())[:20]
                        if not bot_name:
                            available = [candidate for candidate in IRANIAN_BOT_NAMES
                                         if candidate.casefold() not in used_names]
                            if not available:
                                raise ValueError("No unique Iranian bot name is available.")
                            bot_name = secrets.choice(available)
                        if bot_name.casefold() in used_names:
                            raise ValueError("Each player and bot needs a different name.")
                        used_names.add(bot_name.casefold())
                        used_seats.add(bot_seat)
                        players[bot_seat] = {"name": bot_name, "seen": now, "online": True, "bot": True}
                    requested_settings = body.get("settings", {})
                    target = requested_settings.get("target", 3) if isinstance(requested_settings, dict) else 3
                    target = 7 if str(target) == "7" else 3
                    room = {"code": code, "host": 0, "players": players, "status": "waiting",
                            "game": None, "settings": {"target": target}, "version": 0, "created": now, "touched": now}
                    ROOMS[code] = room
                    origin = self.server.public_url or f"http://{lan_ip()}:{self.server.server_address[1]}"
                    join_url = origin.rstrip("/") + f"/games/hokm/index.html?room={code}"
                    self.send_json(201, {"token": token, "join_url": join_url, "room": room_public(room, token)})
                    return
                code = str(body.get("code", "")).upper()
                room = ROOMS.get(code)
                if not room:
                    self.send_json(404, {"error": "اتاق پیدا نشد یا بسته شده است."})
                    return
                if action == "join":
                    token = str(body.get("token", ""))
                    seat = next((i for i, p in enumerate(room["players"])
                                 if p and p.get("token") == token and not p.get("bot")), -1) if token else -1
                    if seat < 0:
                        seat = next((i for i, p in enumerate(room["players"]) if p is None), -1)
                        if seat < 0:
                            self.send_json(409, {"error": "این اتاق چهار بازیکن دارد."})
                            return
                        if any(p and p.get("name", "").casefold() == name.casefold()
                               for p in room["players"]):
                            self.send_json(409, {"error": "نام بازیکن یا بات در این اتاق تکراری است."})
                            return
                        token = secrets.token_urlsafe(24)
                        room["players"][seat] = {"token": token, "name": name, "seen": time.time(), "online": True, "bot": False}
                        bump(room)
                    else:
                        update = {"seen": time.time(), "online": True}
                        if str(body.get("name", "")).strip():
                            update["name"] = name
                        room["players"][seat].update(update)
                    origin = self.server.public_url or f"http://{lan_ip()}:{self.server.server_address[1]}"
                    join_url = origin.rstrip("/") + f"/games/hokm/index.html?room={code}"
                    self.send_json(200, {"token": token, "join_url": join_url, "room": room_public(room, token)})
                    return
                token = str(body.get("token", ""))
                seat = next((i for i, p in enumerate(room["players"])
                             if p and p.get("token") == token and not p.get("bot")), -1)
                if seat < 0:
                    self.send_json(403, {"error": "نشست این بازیکن معتبر نیست."})
                    return
                player = room["players"][seat]
                player["seen"] = time.time()
                player["online"] = True
                game = room["game"]
                if action == "seat":
                    if seat != room["host"] or room["status"] != "waiting":
                        raise PermissionError("Only the host can configure seats before the game starts.")
                    bot_seat = int(body.get("seat", -1))
                    if bot_seat < 1 or bot_seat > 3:
                        raise ValueError("Choose a seat from 2 to 4.")
                    mode = str(body.get("mode", ""))
                    current = room["players"][bot_seat]
                    if mode == "human":
                        if current and not current.get("bot"):
                            raise ValueError("A human player has already joined that seat.")
                        room["players"][bot_seat] = None
                    elif mode == "bot":
                        if current and not current.get("bot"):
                            raise ValueError("A human player has already joined that seat.")
                        bot_name = " ".join(str(body.get("name", "")).split())[:20]
                        used_names = {p["name"].casefold() for i, p in enumerate(room["players"])
                                      if p and i != bot_seat}
                        if not bot_name:
                            available = [candidate for candidate in IRANIAN_BOT_NAMES
                                         if candidate.casefold() not in used_names]
                            if not available:
                                raise ValueError("No unique Iranian bot name is available.")
                            bot_name = secrets.choice(available)
                        if bot_name.casefold() in used_names:
                            raise ValueError("Each player and bot needs a different name.")
                        room["players"][bot_seat] = {"name": bot_name, "seen": now, "online": True, "bot": True}
                    else:
                        raise ValueError("Choose Human or Bot for that seat.")
                elif action == "start":
                    if seat != room["host"]:
                        raise PermissionError("فقط سازنده‌ی اتاق می‌تواند بازی را شروع کند.")
                    if room["status"] != "waiting" or any(
                            p is None or (not p.get("bot") and time.time() - p["seen"] > 10)
                            for p in room["players"]):
                        raise ValueError("برای شروع باید هر چهار بازیکن به تالار وصل باشند.")
                    target = body.get("target", room.get("settings", {}).get("target", 3))
                    room["game"] = new_match(7 if str(target) == "7" else 3)
                    room["settings"] = {"target": room["game"]["target"]}
                    room["status"] = "playing"
                    run_room_bots(room)
                elif action == "settings":
                    if seat != room["host"] or room["status"] != "waiting":
                        raise PermissionError("فقط میزبان می‌تواند تنظیمات تالار را تغییر دهد.")
                    room["settings"] = {"target": 7 if str(body.get("target", 3)) == "7" else 3}
                elif not game:
                    raise ValueError("بازی هنوز شروع نشده است.")
                elif action == "trump":
                    if game["phase"] != "trump" or seat != game["hakem"]:
                        raise PermissionError("فقط حاکم می‌تواند خال حکم را انتخاب کند.")
                    trump = int(body.get("suit", -1))
                    if trump not in range(4):
                        raise ValueError("خال حکم نامعتبر است.")
                    deal_after_trump(game, trump)
                    run_room_bots(room)
                elif action == "play":
                    if game["phase"] != "play" or seat != game["turn"]:
                        raise PermissionError("الان نوبت شما نیست.")
                    play_card(game, seat, int(body.get("card", -1)))
                    if game["done"]:
                        room["status"] = "done"
                    else:
                        run_room_bots(room)
                elif action == "next":
                    if game["phase"] != "handover":
                        raise ValueError("هنوز نوبت دست بعد نیست.")
                    new_hand(game)
                    run_room_bots(room)
                elif action == "leave":
                    room["players"][seat] = None
                    if seat == room["host"]:
                        room["host"] = next((i for i, p in enumerate(room["players"])
                                              if p and not p.get("bot")), 0)
                    if not any(p and not p.get("bot") for p in room["players"]):
                        del ROOMS[code]
                        self.send_json(200, {"ok": True})
                        return
                    if room["status"] == "waiting":
                        room["status"] = "waiting"
                else:
                    raise ValueError("این کار پشتیبانی نمی‌شود.")
                bump(room)
                if action == "leave":
                    self.send_json(200, {"ok": True})
                else:
                    self.send_json(200, {"room": room_public(room, token)})
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc) or "درخواست نامعتبر است."})


class LANServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], directory: Path):
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        super().__init__(address, Handler)
        self.directory = directory

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve Chogan and four-player Hokm rooms on a local network.")
    parser.add_argument("--www", type=Path, default=ROOT, help="web root (default: repository www)")
    parser.add_argument("--host", default="::", help="bind address (default: all IPv4 and IPv6 interfaces)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--public-url", default="", help="LAN origin shown in invite QR codes")
    args = parser.parse_args()
    directory = args.www.resolve()
    if not directory.is_dir():
        parser.error(f"web root does not exist: {directory}")
    server = LANServer((args.host, args.port), directory)
    server.public_url = args.public_url
    threading.Thread(target=reap_rooms, name="room-cleanup", daemon=True).start()
    print(f"Chogan: http://127.0.0.1:{args.port}/")
    print(f"LAN:    http://{lan_ip()}:{args.port}/")
    print("Hokm rooms and QR codes are served locally. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Chogan LAN server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
