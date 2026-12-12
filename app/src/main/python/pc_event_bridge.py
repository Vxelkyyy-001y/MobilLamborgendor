"""TikTok event -> local Windows PC Bridge dispatcher for VoxelLive.

This module runs inside the Android Chaquopy runtime. It exposes a loopback-only
configuration API and forwards only validated key events to the paired Windows
bridge. Per-viewer counters/deduplication live for the current LIVE session.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

LOCAL_HOST = "127.0.0.1"
LOCAL_API_PORT = 8769
PC_DEFAULT_PORT = 8768
PC_BRIDGE_CONNECTED = False
PC_BRIDGE_LOCK = threading.RLock()

DEFAULT_CONFIG = {
    "enabled": False,
    "host": "",
    "port": PC_DEFAULT_PORT,
    "token": "",
    "delay_ms": 120,
    "gift_rules": [{"id": "gift-rose", "gift": "Rose", "key": "A", "enabled": True}],
    "like_rules": [],
    "follow_rules": [],
    "share_rules": [],
    "comment_rules": [],
    # Legacy fields remain in the saved config for backward compatibility.
    "like": {"enabled": False, "target": 20, "key": "B"},
    "follow": {"enabled": False, "key": "G"},
    "share": {"enabled": False, "anti_spam": True, "key": "H"},
    "comment": {"enabled": False, "text": "Action", "key": "F"},
}

ALLOWED_KEYS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") | {
    "SPACE", "ENTER", "ESC", "TAB", "BACKSPACE", "UP", "DOWN", "LEFT", "RIGHT",
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
}


def _read(value: Any, *names: str, default=None):
    for name in names:
        if isinstance(value, dict) and name in value:
            return value[name]
        try:
            result = getattr(value, name)
        except Exception:
            continue
        if result is not None:
            return result
    return default


def _user(event):
    user = _read(event, "user", "author", "user_info", default={})
    # Prefer stable platform identifiers for anti-spam/counters; use handle as fallback.
    identifier = _read(user, "user_id", "id", "sec_uid", "unique_id", "uniqueId", "username", "nickname", default="")
    return str(identifier or "").strip().lstrip("@")


def _clean_key(value):
    key = str(value or "").strip().upper()
    return key if key in ALLOWED_KEYS else ""


def _bounded_int(value, default, low, high):
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number))


class PCEventBridge:
    def __init__(self):
        self.backend = None
        self.data_dir = None
        self.config_path = None
        self.httpd = None
        self.api_thread = None
        self.watch_thread = None
        self._lock = threading.RLock()
        self._patched = False
        self._registered = set()
        self._event_types = {}
        self._like_totals = {}
        self._follow_seen = set()
        self._share_seen = set()
        self._active_room_id = ""
        self._last_tiktok_status = "disconnected"
        self._config = json.loads(json.dumps(DEFAULT_CONFIG))
        self._event_counters = {"gift": 0, "like": 0, "follow": 0, "share": 0, "comment": 0, "sent": 0, "failed": 0}

    def bind(self, backend, data_dir):
        self.backend = backend
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.data_dir / "pc_event_bridge.json"
        self._load_config()
        self._start_api()
        self._start_watcher()
        self._patch_tiktok_client()

    def _load_config(self):
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            self._config = self._normalize_config(raw)
        except FileNotFoundError:
            self._save_config_file()
        except Exception as exc:
            print("VoxelLive PC Bridge config ignored: %s" % type(exc).__name__, flush=True)

    def _save_config_file(self):
        if not self.config_path:
            return
        temporary = self.config_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._config, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(temporary), str(self.config_path))

    def _normalize_config(self, raw):
        source = raw if isinstance(raw, dict) else {}
        config = json.loads(json.dumps(DEFAULT_CONFIG))
        config["enabled"] = bool(source.get("enabled", False))
        config["host"] = str(source.get("host", "")).strip()[:253]
        config["port"] = _bounded_int(source.get("port"), PC_DEFAULT_PORT, 1, 65535)
        config["token"] = str(source.get("token", "")).strip()[:128]
        config["delay_ms"] = _bounded_int(source.get("delay_ms"), 120, 40, 2000)

        def clean_id(item, prefix, index):
            value = str(item.get("id", "")).strip()[:64]
            return value or "%s-%d" % (prefix, index + 1)

        # Gift mappings: one saved entry for each gift name/key pair.
        gift_source = source.get("gift_rules", DEFAULT_CONFIG["gift_rules"])
        gifts = []
        if isinstance(gift_source, list):
            for index, item in enumerate(gift_source[:100]):
                if not isinstance(item, dict):
                    continue
                gift = str(item.get("gift", "")).strip()[:50]
                key = _clean_key(item.get("key"))
                if gift and key:
                    gifts.append({"id": clean_id(item, "gift", index), "gift": gift, "key": key, "enabled": bool(item.get("enabled", True))})
        config["gift_rules"] = gifts

        # Read new multi-rule arrays. If absent, migrate the old single-rule object.
        legacy_specs = {
            "like": ("like_rules", {"target": 20, "key": "B"}),
            "follow": ("follow_rules", {"key": "G"}),
            "share": ("share_rules", {"key": "H", "anti_spam": True}),
            "comment": ("comment_rules", {"text": "Action", "key": "F"}),
        }
        for name, (plural, defaults) in legacy_specs.items():
            if isinstance(source.get(plural), list):
                items = source.get(plural, [])
            else:
                legacy = source.get(name, {})
                items = [dict(legacy)] if isinstance(legacy, dict) and legacy.get("enabled") else []
            normalized = []
            for index, item in enumerate(items[:100]):
                if not isinstance(item, dict):
                    continue
                key = _clean_key(item.get("key", defaults["key"]))
                if not key:
                    continue
                entry = {"id": clean_id(item, name, index), "key": key, "enabled": bool(item.get("enabled", True))}
                if name == "like":
                    entry["target"] = _bounded_int(item.get("target"), 20, 1, 1_000_000)
                elif name == "share":
                    entry["anti_spam"] = bool(item.get("anti_spam", True))
                elif name == "comment":
                    entry["text"] = str(item.get("text", "Action"))[:80]
                    if not entry["text"]:
                        continue
                normalized.append(entry)
            config[plural] = normalized

        # Keep legacy object aliases so older dashboard builds can still read a single rule.
        def first_or_default(plural, legacy_name, default):
            first = next((item for item in config[plural] if item.get("enabled")), None)
            if first:
                config[legacy_name] = {k: v for k, v in first.items() if k not in ("id",)}
            else:
                config[legacy_name] = dict(default)
                config[legacy_name]["enabled"] = False
        first_or_default("like_rules", "like", DEFAULT_CONFIG["like"])
        first_or_default("follow_rules", "follow", DEFAULT_CONFIG["follow"])
        first_or_default("share_rules", "share", DEFAULT_CONFIG["share"])
        first_or_default("comment_rules", "comment", DEFAULT_CONFIG["comment"])
        return config

    def get_config(self):
        with self._lock:
            return json.loads(json.dumps(self._config))

    def save_config(self, payload):
        config = self._normalize_config(payload)
        with self._lock:
            self._config = config
            self._save_config_file()
        self._check_bridge_once()
        return config

    def _set_connected(self, value):
        global PC_BRIDGE_CONNECTED
        value = bool(value)
        with PC_BRIDGE_LOCK:
            PC_BRIDGE_CONNECTED = value

    def _bridge_url(self, path):
        config = self.get_config()
        host = config.get("host", "")
        port = int(config.get("port", PC_DEFAULT_PORT))
        return "http://%s:%d%s" % (host, port, path)

    def _headers(self):
        token = self.get_config().get("token", "")
        return {"Content-Type": "application/json", "X-VoxelLive-Token": token, "User-Agent": "VoxelLive-Android/3.3.1"}

    def _check_bridge_once(self):
        config = self.get_config()
        if not config.get("enabled") or not config.get("host") or not config.get("token"):
            self._set_connected(False)
            return False
        request = urllib.request.Request(self._bridge_url("/health"), headers=self._headers(), method="GET")
        try:
            with urllib.request.urlopen(request, timeout=1.2) as response:
                data = json.loads(response.read(4096).decode("utf-8"))
                connected = response.status == 200 and data.get("ok") is True
        except Exception:
            connected = False
        self._set_connected(connected)
        return connected

    def _start_watcher(self):
        if self.watch_thread and self.watch_thread.is_alive():
            return
        def watch():
            while True:
                try:
                    state = getattr(self.backend, "state", {}) or {}
                    self.on_tiktok_status(state.get("tiktok_status", "disconnected"))
                except Exception:
                    self.on_tiktok_status("disconnected")
                self._check_bridge_once()
                time.sleep(3.0)
        self.watch_thread = threading.Thread(target=watch, name="VoxelLive-PC-Bridge-Watch", daemon=True)
        self.watch_thread.start()

    def snapshot(self):
        with PC_BRIDGE_LOCK:
            connected = PC_BRIDGE_CONNECTED
        config = self.get_config()
        return {
            "ok": True,
            "enabled": config["enabled"],
            "connected": connected,
            "host": config["host"],
            "port": config["port"],
            "events": dict(self._event_counters),
            "available_events": sorted(self._event_types.keys()),
        }

    def _start_api(self):
        if self.httpd is not None:
            return
        manager = self
        class Handler(BaseHTTPRequestHandler):
            def _reply(self, status, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1:8766")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()
                self.wfile.write(body)
            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1:8766")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Max-Age", "600")
                self.send_header("Content-Length", "0")
                self.end_headers()
            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/config": self._reply(200, manager.get_config())
                elif path == "/status": self._reply(200, manager.snapshot())
                else: self._reply(404, {"ok": False, "message": "Not found"})
            def do_POST(self):
                path = self.path.split("?", 1)[0]
                if path not in ("/config", "/simulate"):
                    self._reply(404, {"ok": False, "message": "Not found"}); return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length < 2 or length > 65536: raise ValueError("Invalid body length")
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    if path == "/config":
                        config = manager.save_config(payload)
                        self._reply(200, {"ok": True, "config": config, "status": manager.snapshot()})
                    else:
                        result = manager.simulate_gift(str(payload.get("gift", "")))
                        self._reply(200 if result.get("ok") else 400, result)
                except Exception as exc:
                    self._reply(400, {"ok": False, "message": str(exc)[:160]})
            def log_message(self, *_args): return
        class LoopbackServer(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True
        try:
            self.httpd = LoopbackServer((LOCAL_HOST, LOCAL_API_PORT), Handler)
        except OSError as exc:
            print("VoxelLive PC Bridge local API unavailable: %s" % type(exc).__name__, flush=True)
            return
        self.api_thread = threading.Thread(target=self.httpd.serve_forever, name="VoxelLive-PC-Event-API", daemon=True)
        self.api_thread.start()

    def _patch_tiktok_client(self):
        if self._patched:
            return
        try:
            import TikTokLive
            import TikTokLive.events as events
            client_class = TikTokLive.TikTokLiveClient
        except Exception as exc:
            print("VoxelLive PC Bridge cannot load TikTok event types: %s" % type(exc).__name__, flush=True)
            return
        names = ("GiftEvent", "LikeEvent", "FollowEvent", "ShareEvent", "CommentEvent", "LiveEndEvent")
        self._event_types = {name.removesuffix("Event").lower(): getattr(events, name) for name in names if getattr(events, name, None) is not None}
        original_add = getattr(client_class, "add_listener", None)
        original_init = getattr(client_class, "__init__", None)
        if not callable(original_add) or not callable(original_init):
            return
        manager = self
        marker = "_voxellive_pc_event_listener_"
        def install(client):
            for event_name, event_class in manager._event_types.items():
                attribute = marker + event_name
                if getattr(client, attribute, False):
                    continue
                async def callback(event, kind=event_name):
                    await manager.handle_event(kind, event)
                try:
                    original_add(client, event_class, callback)
                    setattr(client, attribute, True)
                except Exception as exc:
                    print("VoxelLive PC Bridge listener %s failed: %s" % (event_name, type(exc).__name__), flush=True)
        if not getattr(original_init, "_voxellive_pc_event_init_patch", False):
            @__import__("functools").wraps(original_init)
            def init_with_events(client, *args, **kwargs):
                result = original_init(client, *args, **kwargs)
                install(client)
                return result
            init_with_events._voxellive_pc_event_init_patch = True
            client_class.__init__ = init_with_events
        for value in vars(self.backend).values():
            try:
                if isinstance(value, client_class): install(value)
            except Exception:
                pass
        self._patched = True
        print("VoxelLive PC Bridge listeners: %s" % ", ".join(sorted(self._event_types)), flush=True)

    async def handle_event(self, kind, event):
        kind = str(kind).lower()
        if kind == "liveend":
            with self._lock:
                self._like_totals.clear()
                self._follow_seen.clear()
                self._share_seen.clear()
                self._active_room_id = ""
            return

        config = self.get_config()
        if not config.get("enabled"):
            return
        username = _user(event) or "unknown"
        common = _read(event, "common", default={})
        room_id = str(_read(event, "room_id", "roomId", default=_read(common, "room_id", "roomId", default="")) or "")
        if room_id:
            with self._lock:
                if self._active_room_id and self._active_room_id != room_id:
                    self._like_totals.clear()
                    self._follow_seen.clear()
                    self._share_seen.clear()
                self._active_room_id = room_id

        matched = []
        repeats = 1
        if kind == "gift":
            gift = _read(event, "gift", "gift_info", default={})
            streakable = bool(_read(gift, "streakable", default=(_read(gift, "type", default=0) == 1)))
            if streakable and bool(_read(event, "streaking", default=False)):
                return
            gift_name = _read(gift, "name", "gift_name", default=None) or _read(event, "gift_name", "name", default="")
            gift_name = str(gift_name or "").strip()
            matched = [rule for rule in config.get("gift_rules", []) if rule.get("enabled") and str(rule.get("gift", "")).casefold() == gift_name.casefold()]
            quantity = _read(event, "repeat_count", "repeatCount", "gift_count", "giftCount", "quantity", "count", default=1)
            repeats = _bounded_int(quantity, 1, 1, 100)
        elif kind == "like":
            rules = [rule for rule in config.get("like_rules", []) if rule.get("enabled")]
            if not rules:
                return
            delta = _bounded_int(_read(event, "count", "like_count", "likeCount", default=1), 1, 1, 1_000_000)
            with self._lock:
                previous = self._like_totals.get(username, 0)
                current = previous + delta
                self._like_totals[username] = current
            # Each saved Like rule has its own cumulative threshold for every viewer.
            for rule in rules:
                target = _bounded_int(rule.get("target"), 20, 1, 1_000_000)
                crossings = (current // target) - (previous // target)
                if crossings > 0:
                    matched.append((rule, crossings))
        elif kind == "follow":
            rules = [rule for rule in config.get("follow_rules", []) if rule.get("enabled")]
            if not rules:
                return
            with self._lock:
                if username in self._follow_seen:
                    return
                self._follow_seen.add(username)
            matched = rules
        elif kind == "share":
            rules = [rule for rule in config.get("share_rules", []) if rule.get("enabled")]
            for rule in rules:
                rule_id = str(rule.get("id", "share"))
                seen_key = rule_id + ":" + username
                with self._lock:
                    if rule.get("anti_spam") and seen_key in self._share_seen:
                        continue
                    if rule.get("anti_spam"):
                        self._share_seen.add(seen_key)
                matched.append(rule)
        elif kind == "comment":
            actual = str(_read(event, "comment", "content", "text", default=""))
            matched = [rule for rule in config.get("comment_rules", []) if rule.get("enabled") and actual == str(rule.get("text", ""))]
        else:
            return

        if not matched:
            return
        with self._lock:
            self._event_counters[kind] = self._event_counters.get(kind, 0) + 1
        if kind == "like":
            for rule, count in matched:
                key = _clean_key(rule.get("key"))
                if key:
                    self._dispatch_key(kind, username, key, count, config.get("delay_ms", 120))
        else:
            for rule in matched:
                key = _clean_key(rule.get("key"))
                if key:
                    self._dispatch_key(kind, username, key, repeats, config.get("delay_ms", 120))

    def simulate_gift(self, gift_name):
        """Send a saved Gift mapping to the paired Windows PC as a manual test."""
        name = str(gift_name or "").strip()[:50]
        if not name:
            return {"ok": False, "message": "Pilih gift yang ingin disimulasikan."}
        config = self.get_config()
        if not config.get("enabled"):
            return {"ok": False, "message": "Hubungkan PC Bridge terlebih dahulu."}
        rule = next((item for item in config.get("gift_rules", []) if item.get("enabled") and str(item.get("gift", "")).casefold() == name.casefold()), None)
        if not rule:
            return {"ok": False, "message": "Gift belum tersimpan atau sedang dinonaktifkan."}
        if not self._check_bridge_once():
            return {"ok": False, "message": "PC Bridge belum terhubung. Periksa IP, pairing code, dan firewall."}
        key = _clean_key(rule.get("key"))
        if not key:
            return {"ok": False, "message": "Keybind gift tidak valid."}
        self._dispatch_key("gift-simulation", "local-test", key, 1, config.get("delay_ms", 120))
        return {"ok": True, "message": "Simulasi %s dikirim ke tombol %s." % (name, key), "gift": name, "key": key}

    def _dispatch_key(self, kind, username, key, repeats, delay_ms):
        def send():
            config = self.get_config()
            if not config.get("enabled") or not self._check_bridge_once():
                with self._lock: self._event_counters["failed"] += 1
                return
            payload = {"type": kind, "username": username[:50], "key": key, "repeat": _bounded_int(repeats, 1, 1, 100), "delay_ms": _bounded_int(delay_ms, 120, 40, 2000)}
            request = urllib.request.Request(self._bridge_url("/event"), data=json.dumps(payload).encode("utf-8"), headers=self._headers(), method="POST")
            try:
                with urllib.request.urlopen(request, timeout=2.0) as response:
                    result = json.loads(response.read(4096).decode("utf-8"))
                    if response.status != 200 or not result.get("ok"):
                        raise RuntimeError("PC Bridge rejected event")
                with self._lock: self._event_counters["sent"] += 1
            except Exception as exc:
                self._set_connected(False)
                with self._lock: self._event_counters["failed"] += 1
                print("VoxelLive PC Bridge event send failed: %s" % type(exc).__name__, flush=True)
        threading.Thread(target=send, name="VoxelLive-PC-Key-Event", daemon=True).start()

    def on_tiktok_status(self, status):
        """Track connection state without resetting a LIVE session on reconnect.

        Follow/Share deduplication and per-viewer Like counters are reset only
        by LiveEndEvent or a changed room ID. A temporary network disconnect
        must not let the same viewer trigger Follow again during the same LIVE.
        """
        self._last_tiktok_status = str(status or "disconnected").lower()


PC_EVENT_BRIDGE = PCEventBridge()
