"""
Cliente mínimo do obs-websocket v5 (já vem no OBS 28+), usado SÓ para a proteção:
cria/configura/mantém ligado o Limitador (e opcionalmente um Compressor) na fonte
de áudio da mesa. Não inicia nem para a live.

No OBS: Ferramentas > Configurações do servidor WebSocket > Ativar (porta 4455).
Só biblioteca padrão.
"""
import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time
import uuid
import logging

log = logging.getLogger("obs")

LIMITER_NAME = "X32 Limitador"
COMP_NAME = "X32 Compressor"


class _WS:
    """WebSocket cliente simples (RFC 6455), só texto."""

    def __init__(self, host, port, timeout=5):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
               f"Sec-WebSocket-Protocol: obswebsocket.json\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise ConnectionError("OBS fechou a conexão")
            resp += chunk
        if b" 101 " not in resp.split(b"\r\n")[0]:
            raise ConnectionError("handshake recusado: " + resp.split(b"\r\n")[0].decode())
        self._extra = resp.split(b"\r\n\r\n", 1)[1]
        self.sock.settimeout(None)
        self._send_lock = threading.Lock()

    def _recv_exact(self, n):
        out = b""
        if self._extra:
            out, self._extra = self._extra[:n], self._extra[n:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("conexão encerrada")
            out += chunk
        return out

    def _frame(self, op, data):
        hdr = bytearray([0x80 | op])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126); hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127); hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        return bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data))

    def send(self, text: str):
        with self._send_lock:
            self.sock.sendall(self._frame(0x1, text.encode()))

    def recv(self) -> str:
        msg = b""
        while True:
            b0, b1 = self._recv_exact(2)
            op = b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            if b1 & 0x80:
                m = self._recv_exact(4)
                payload = bytes(b ^ m[i % 4] for i, b in enumerate(self._recv_exact(n)))
            else:
                payload = self._recv_exact(n)
            if op == 0x8:
                raise ConnectionError("OBS fechou o websocket")
            if op == 0x9:
                with self._send_lock:
                    self.sock.sendall(self._frame(0xA, payload))
                continue
            if op in (0x1, 0x0):
                msg += payload
                if b0 & 0x80:
                    return msg.decode()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class OBSError(RuntimeError):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


class OBS:
    def __init__(self, host="127.0.0.1", port=4455, password="", dry_run=False):
        self.host, self.port, self.password = host, int(port), password
        self.dry_run = dry_run
        self.ws = None
        self.connected = False
        self.last_error = ""
        self.on_connect = None          # callback chamado a cada (re)conexão
        self._pending = {}
        self._stop = threading.Event()
        self._fake_filters = {}         # simulação: {(fonte, filtro): {...}}

    def start(self):
        if self.dry_run:
            self.connected = True
            if self.on_connect:
                threading.Thread(target=self.on_connect, daemon=True).start()
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def reconfigure(self, host, port, password):
        self.host, self.port, self.password = host, int(port), password
        if self.ws:
            self.ws.close()        # o _loop reconecta com os dados novos

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._connect()
                if self.on_connect:
                    threading.Thread(target=self.on_connect, daemon=True).start()
                while True:
                    self._handle(json.loads(self.ws.recv()))
            except Exception as e:
                if self.connected:
                    log.warning("OBS desconectado: %s", e)
                self.last_error = str(e) if not isinstance(e, ConnectionRefusedError) else "OBS fechado ou WebSocket desativado"
                self.connected = False
                if self.ws:
                    self.ws.close()
                self._stop.wait(3)

    def _connect(self):
        self.ws = _WS(self.host, self.port)
        hello = json.loads(self.ws.recv())
        ident = {"rpcVersion": 1, "eventSubscriptions": 0}
        auth = hello.get("d", {}).get("authentication")
        if auth:
            secret = base64.b64encode(hashlib.sha256((self.password + auth["salt"]).encode()).digest()).decode()
            ident["authentication"] = base64.b64encode(
                hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
        self.ws.send(json.dumps({"op": 1, "d": ident}))
        ok = json.loads(self.ws.recv())
        if ok.get("op") != 2:
            raise ConnectionError("senha do WebSocket do OBS incorreta")
        self.connected = True
        self.last_error = ""
        log.info("conectado ao OBS em %s:%s", self.host, self.port)

    def _handle(self, msg):
        if msg.get("op") == 7:
            d = msg.get("d", {})
            rid = d.get("requestId")
            if rid in self._pending:
                self._pending[rid]["resp"] = d
                self._pending[rid]["ev"].set()

    def request(self, rtype, data=None, timeout=4):
        if self.dry_run:
            return self._fake(rtype, data or {})
        if not self.connected:
            raise OBSError("OBS não conectado")
        rid = str(uuid.uuid4())
        ev = threading.Event()
        self._pending[rid] = {"ev": ev}
        payload = {"requestType": rtype, "requestId": rid}
        if data:
            payload["requestData"] = data
        self.ws.send(json.dumps({"op": 6, "d": payload}))
        if not ev.wait(timeout):
            self._pending.pop(rid, None)
            raise OBSError(f"OBS não respondeu a {rtype}")
        resp = self._pending.pop(rid)["resp"]
        st = resp.get("requestStatus", {})
        if not st.get("result"):
            raise OBSError(f"{rtype}: {st.get('comment', st.get('code'))}", st.get("code"))
        return resp.get("responseData", {}) or {}

    # ------------------------------------------------------------ fontes e filtros
    def audio_inputs(self):
        """Nomes das fontes do OBS que têm áudio."""
        names = []
        for inp in self.request("GetInputList").get("inputs", []):
            try:
                self.request("GetInputVolume", {"inputName": inp["inputName"]})
                names.append(inp["inputName"])
            except OBSError:
                pass
        return names

    def get_filter(self, source, name):
        try:
            return self.request("GetSourceFilter", {"sourceName": source, "filterName": name})
        except OBSError as e:
            if e.code == 600:       # ResourceNotFound
                return None
            raise

    def ensure_filter(self, source, name, kind, settings, enabled=True):
        """Cria o filtro se não existir; senão atualiza. Retorna True se precisou mudar algo."""
        f = self.get_filter(source, name)
        if f is None:
            self.request("CreateSourceFilter", {"sourceName": source, "filterName": name,
                                                "filterKind": kind, "filterSettings": settings})
            if not enabled:
                self.request("SetSourceFilterEnabled", {"sourceName": source, "filterName": name,
                                                        "filterEnabled": False})
            return True
        changed = False
        cur = f.get("filterSettings", {})
        if any(abs(float(cur.get(k, 1e9)) - float(v)) > 1e-6 for k, v in settings.items()):
            self.request("SetSourceFilterSettings", {"sourceName": source, "filterName": name,
                                                     "filterSettings": settings, "overlay": True})
            changed = True
        if bool(f.get("filterEnabled")) != enabled:
            self.request("SetSourceFilterEnabled", {"sourceName": source, "filterName": name,
                                                    "filterEnabled": enabled})
            changed = True
        return changed

    def move_filter_last(self, source, name):
        lst = self.request("GetSourceFilterList", {"sourceName": source}).get("filters", [])
        if lst and lst[-1].get("filterName") != name:
            self.request("SetSourceFilterIndex", {"sourceName": source, "filterName": name,
                                                  "filterIndex": len(lst) - 1})

    def disable_filter(self, source, name):
        if self.get_filter(source, name) is not None:
            self.request("SetSourceFilterEnabled", {"sourceName": source, "filterName": name,
                                                    "filterEnabled": False})

    # ------------------------------------------------------------ simulação
    def _fake(self, rtype, d):
        F = self._fake_filters
        if rtype == "GetInputList":
            return {"inputs": [{"inputName": "Áudio da Mesa (X-USB)"}, {"inputName": "Câmera 1"}]}
        if rtype == "GetInputVolume":
            if d["inputName"] == "Câmera 1":
                raise OBSError("sem áudio", 604)
            return {"inputVolumeDb": 0.0}
        key = (d.get("sourceName"), d.get("filterName"))
        if rtype == "GetSourceFilter":
            if key not in F:
                raise OBSError("não existe", 600)
            return F[key]
        if rtype == "CreateSourceFilter":
            F[key] = {"filterEnabled": True, "filterKind": d["filterKind"],
                      "filterSettings": dict(d["filterSettings"]), "filterIndex": len(F)}
            return {}
        if rtype == "SetSourceFilterSettings":
            F[key]["filterSettings"].update(d["filterSettings"]); return {}
        if rtype == "SetSourceFilterEnabled":
            F[key]["filterEnabled"] = d["filterEnabled"]; return {}
        if rtype == "GetSourceFilterList":
            items = [dict(filterName=k[1], **v) for k, v in F.items() if k[0] == d["sourceName"]]
            return {"filters": sorted(items, key=lambda x: x["filterIndex"])}
        if rtype == "SetSourceFilterIndex":
            F[key]["filterIndex"] = 999; return {}
        return {}
