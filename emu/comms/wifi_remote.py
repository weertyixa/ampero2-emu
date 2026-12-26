"""PC Wi-Fi / LAN Mobile Remote Server for Hotone Ampero II / II Stage.

Runs a lightweight `aiohttp` HTTP + WebSocket server on 0.0.0.0:<port> (default 8380).
Open the displayed URL on any phone/tablet on the same Wi-Fi network for a live,
touch-friendly dark Hotone controller (presets, scenes, 12-slot bypass chain,
parameter sliders, drums, looper, tuner, meters, Test DI).
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from typing import Any, Callable, Dict, Optional, Set

from aiohttp import WSMsgType, web


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.2)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


_MOBILE_HTML = r"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>Ampero II Remote</title>
<style>
  :root {
    --bg: #0c0f14; --panel: #151a22; --panel2: #1d2430; --bd: #2c3544;
    --acc: #38dc86; --blue: #54b2ff; --amber: #f2b842; --red: #f25454; --txt: #e8eef6; --mut: #8e9cb2;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body { margin: 0; font-family: -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--txt); padding: 10px; }
  .card { background: var(--panel); border: 1px solid var(--bd); border-radius: 12px; padding: 12px; margin-bottom: 10px; }
  .hdr { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .brand { font-weight: 800; color: var(--acc); font-size: 16px; letter-spacing: 0.5px; }
  .dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; background: var(--red); margin-right: 5px; }
  .dot.on { background: var(--acc); box-shadow: 0 0 8px var(--acc); }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .btn { flex: 1; min-height: 44px; border-radius: 9px; border: 1px solid var(--bd); background: var(--panel2); color: var(--txt); font-weight: 700; font-size: 14px; cursor: pointer; padding: 8px 12px; }
  .btn:active { transform: scale(0.97); }
  .btn.active { background: var(--acc); color: #0a1410; border-color: #7bf5b3; }
  .btn.amber.active { background: var(--amber); color: #161208; border-color: #ffd778; }
  .btn.blue.active { background: var(--blue); color: #08131d; border-color: #9dd4ff; }
  .pname { font-size: 20px; font-weight: 800; text-align: center; padding: 6px 0; }
  .sub { font-size: 12px; color: var(--mut); text-align: center; }
  .chain { display: grid; grid-template-columns: repeat(auto-fill, minmax(96px, 1fr)); gap: 7px; }
  .slot { padding: 10px 6px; border-radius: 9px; border: 1px solid var(--bd); background: #12161d; text-align: center; cursor: pointer; }
  .slot.on { border-color: var(--acc); background: #12291e; }
  .slot.empty { opacity: 0.35; }
  .slot .sid { font-size: 10px; color: var(--mut); }
  .slot .snm { font-size: 12px; font-weight: 700; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .meter { height: 10px; background: #090c10; border-radius: 5px; overflow: hidden; border: 1px solid var(--bd); flex: 1; }
  .meter > div { height: 100%; background: linear-gradient(90deg, var(--acc), var(--amber) 75%, var(--red)); width: 0%; transition: width 60ms linear; }
  .slider-row { display: flex; align-items: center; gap: 10px; margin: 8px 0; }
  .slider-row label { width: 78px; font-size: 12px; color: var(--mut); font-weight: 700; }
  .slider-row input[type=range] { flex: 1; accent-color: var(--acc); height: 28px; }
  .slider-row span { width: 38px; text-align: right; font-family: monospace; font-size: 13px; }
  .tuner { display: flex; justify-content: space-between; align-items: center; font-family: monospace; }
  .note { font-size: 26px; font-weight: 800; color: var(--amber); }
</style>
</head>
<body>
  <div class="card hdr">
    <div><span class="dot" id="dot"></span><span class="brand" id="model">AMPERO II STAGE</span></div>
    <div style="font-size:12px;color:var(--mut)" id="status">Connecting...</div>
  </div>

  <div class="card">
    <div class="row">
      <button class="btn" style="flex:0 0 58px" onclick="act('prev_preset')">◀</button>
      <div style="flex:1;min-width:140px">
        <div class="pname" id="pname">—</div>
        <div class="sub" id="psub">P000 | 120 BPM</div>
      </div>
      <button class="btn" style="flex:0 0 58px" onclick="act('next_preset')">▶</button>
    </div>
    <div class="row" style="margin-top:10px" id="scenes"></div>
  </div>

  <div class="card">
    <div class="row" style="margin-bottom:8px">
      <span style="font-size:11px;color:var(--mut);width:32px">IN</span>
      <div class="meter"><div id="m_in"></div></div>
      <span style="font-size:11px;color:var(--mut);width:32px;text-align:right">OUT</span>
      <div class="meter"><div id="m_out"></div></div>
    </div>
    <div class="tuner">
      <span class="note" id="tnote">--</span>
      <span id="tfreq" style="color:var(--mut)">0.0 Hz</span>
      <span id="tcents" style="color:var(--blue)">0 c</span>
    </div>
  </div>

  <div class="card">
    <div style="font-size:11px;color:var(--mut);font-weight:700;margin-bottom:8px">SIGNAL CHAIN (TAP TO TOGGLE)</div>
    <div class="chain" id="chain"></div>
  </div>

  <div class="card">
    <div style="font-size:11px;color:var(--mut);font-weight:700;margin-bottom:6px">MASTER &amp; QUICK CONTROLS</div>
    <div class="slider-row">
      <label>MASTER</label>
      <input type="range" min="0" max="150" value="100" id="sl_master" oninput="act('set_master',{value:this.value/100.0})">
      <span id="v_master">100</span>
    </div>
    <div class="row" style="margin-top:10px">
      <button class="btn amber" id="btn_di" onclick="act('toggle_di')">Test DI</button>
      <button class="btn blue" id="btn_drum" onclick="act('toggle_drums')">Drums</button>
      <button class="btn" id="btn_loop" onclick="act('looper_tap')">Looper</button>
    </div>
  </div>

<script>
let ws = null;
function connect() {
  const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
  ws = new WebSocket(proto + location.host + '/ws');
  ws.onopen = () => { document.getElementById('dot').classList.add('on'); document.getElementById('status').textContent = 'LIVE Wi-Fi'; };
  ws.onclose = () => { document.getElementById('dot').classList.remove('on'); document.getElementById('status').textContent = 'Reconnecting...'; setTimeout(connect, 1200); };
  ws.onmessage = (ev) => { try { render(JSON.parse(ev.data)); } catch(e){} };
}
function act(action, args={}) {
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({action, ...args}));
  else fetch('/api/action', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action, ...args})});
}
function render(s) {
  document.getElementById('model').textContent = (s.model || 'MP-380').toUpperCase() === 'MP350' ? 'AMPERO II' : 'AMPERO II STAGE';
  document.getElementById('pname').textContent = s.preset_name || '—';
  document.getElementById('psub').textContent = `P${String(s.preset_idx||0).padStart(3,'0')}  |  Scene ${(s.scene_idx||0)+1}  |  ${Math.round(s.bpm||120)} BPM`;
  const scCount = s.scene_count || 5;
  const scEl = document.getElementById('scenes');
  if (scEl.children.length !== scCount) {
    scEl.innerHTML = '';
    for (let i=0;i<scCount;i++) {
      const b = document.createElement('button');
      b.className = 'btn'; b.textContent = 'S' + (i+1);
      b.onclick = () => act('set_scene', {scene_idx: i});
      scEl.appendChild(b);
    }
  }
  for (let i=0;i<scCount;i++) scEl.children[i].classList.toggle('active', i === (s.scene_idx||0));

  const chEl = document.getElementById('chain');
  const slots = s.slots || [];
  chEl.innerHTML = '';
  for (const sl of slots) {
    const d = document.createElement('div');
    d.className = 'slot ' + (sl.empty ? 'empty' : (sl.bypassed ? '' : 'on'));
    d.innerHTML = `<div class="sid">S${sl.slot+1} ${sl.empty?'EMPTY':(sl.bypassed?'OFF':'ON')}</div><div class="snm">${sl.name || sl.backend || '—'}</div>`;
    if (!sl.empty) d.onclick = () => act('toggle_slot', {slot: sl.slot});
    chEl.appendChild(d);
  }
  const m = s.meters || {};
  document.getElementById('m_in').style.width = Math.min(100, Math.round((m.in_peak||0)*100)) + '%';
  document.getElementById('m_out').style.width = Math.min(100, Math.round((m.out_peak||0)*100)) + '%';
  const t = s.tuner || {};
  document.getElementById('tnote').textContent = (t.confidence||0) > 0.4 ? (t.note || '--') : '--';
  document.getElementById('tfreq').textContent = ((t.freq_hz||0)).toFixed(1) + ' Hz';
  document.getElementById('tcents').textContent = Math.round(t.cents||0) + ' c';
  document.getElementById('btn_di').classList.toggle('active', !!s.test_di);
  document.getElementById('btn_drum').classList.toggle('active', !!s.drums_on);
  const mv = Math.round((s.master_vol !== undefined ? s.master_vol : 1.0) * 100);
  document.getElementById('v_master').textContent = mv;
}
connect();
</script>
</body>
</html>
"""


class WifiRemoteServer:
    """Thread-hosted aiohttp HTTP + WebSocket remote server for mobile control."""

    def __init__(
        self,
        get_state: Callable[[], Dict[str, Any]],
        on_action: Callable[[str, Dict[str, Any]], None],
        host: str = "0.0.0.0",
        port: int = 8380,
    ) -> None:
        self.get_state = get_state
        self.on_action = on_action
        self.host = host
        self.port = int(port)
        self.lan_ip = get_lan_ip()
        self.url = f"http://{self.lan_ip}:{self.port}"
        self.active = False
        self.status = "Wi-Fi: idle"
        self.client_count = 0

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._runner: Optional[web.AppRunner] = None
        self._stop_evt: Optional[asyncio.Event] = None
        self._ws_clients: Set[web.WebSocketResponse] = set()
        self._ready = threading.Event()
        self._start_err = ""

    def start(self) -> tuple[bool, str]:
        if self.active:
            return True, self.url
        self._ready.clear()
        self._start_err = ""
        self._thread = threading.Thread(target=self._run_loop, name="ampero-wifi-remote", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self.active, (self.url if self.active else (self._start_err or "Wi-Fi start timeout"))

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:
            self._start_err = str(exc)
            self.active = False
            self.status = f"Wi-Fi err"
            self._ready.set()
        finally:
            loop.close()

    async def _serve(self) -> None:
        self._stop_evt = asyncio.Event()
        app = web.Application()
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/api/state", self._handle_state)
        app.router.add_post("/api/action", self._handle_action)
        app.router.add_get("/ws", self._handle_ws)

        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()

        self.active = True
        self.status = f"Wi-Fi {self.lan_ip}:{self.port}"
        self._ready.set()

        bcast_task = asyncio.create_task(self._broadcast_loop())
        await self._stop_evt.wait()
        bcast_task.cancel()
        for ws in list(self._ws_clients):
            await ws.close()
        await self._runner.cleanup()
        self.active = False
        self.status = "Wi-Fi: stopped"

    async def _handle_index(self, _req: web.Request) -> web.Response:
        return web.Response(text=_MOBILE_HTML, content_type="text/html")

    async def _handle_state(self, _req: web.Request) -> web.Response:
        return web.json_response(self.get_state())

    async def _handle_action(self, req: web.Request) -> web.Response:
        try:
            data = await req.json()
            action = str(data.pop("action", ""))
            if action:
                self.on_action(action, data)
            return web.json_response({"ok": True, "state": self.get_state()})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def _handle_ws(self, req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0)
        await ws.prepare(req)
        self._ws_clients.add(ws)
        self.client_count = len(self._ws_clients)
        try:
            await ws.send_str(json.dumps(self.get_state()))
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        action = str(data.pop("action", ""))
                        if action:
                            self.on_action(action, data)
                        await ws.send_str(json.dumps(self.get_state()))
                    except Exception:
                        pass
        finally:
            self._ws_clients.discard(ws)
            self.client_count = len(self._ws_clients)
        return ws

    async def _broadcast_loop(self) -> None:
        while not (self._stop_evt and self._stop_evt.is_set()):
            await asyncio.sleep(0.066)  # ~15 Hz
            if not self._ws_clients:
                continue
            try:
                payload = json.dumps(self.get_state())
            except Exception:
                continue
            dead = []
            for ws in list(self._ws_clients):
                try:
                    await ws.send_str(payload)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self._ws_clients.discard(ws)
            self.client_count = len(self._ws_clients)

    def stop(self) -> None:
        if self._loop and self._stop_evt:
            try:
                self._loop.call_soon_threadsafe(self._stop_evt.set)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.active = False
