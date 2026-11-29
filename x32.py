"""
Driver OSC para Behringer X32 / M32 (porta UDP 10023).

Só usa a biblioteca padrão do Python. Fala o protocolo OSC da X32:
  - /xremote  -> pede que a mesa envie de volta toda alteração (renovar a cada ~9 s)
  - /ch/01/mix/fader  ,f  0.0..1.0
  - /ch/01/mix/on     ,i  1 = ligado (som passa) | 0 = mutado
  - /dca/1/on, /dca/1/fader, /config/mute/1..6, /main/st/..., /bus/01/..., /mtx/01/...
"""
import socket
import struct
import threading
import time
import math
import logging

log = logging.getLogger("x32")


# ---------------------------------------------------------------- OSC básico
def _pad(b: bytes) -> bytes:
    return b + b"\x00" * (4 - len(b) % 4)


def osc_encode(address: str, *args) -> bytes:
    tags = ","
    payload = b""
    for a in args:
        if isinstance(a, bool):
            a = int(a)
        if isinstance(a, int):
            tags += "i"
            payload += struct.pack(">i", a)
        elif isinstance(a, float):
            tags += "f"
            payload += struct.pack(">f", a)
        elif isinstance(a, str):
            tags += "s"
            payload += _pad(a.encode())
        else:
            raise TypeError(f"tipo OSC não suportado: {type(a)}")
    return _pad(address.encode()) + _pad(tags.encode()) + payload


def _read_str(data: bytes, i: int):
    end = data.index(b"\x00", i)
    s = data[i:end].decode(errors="replace")
    i = end + 1
    i += (4 - i % 4) % 4
    return s, i


def osc_decode(data: bytes):
    address, i = _read_str(data, 0)
    if i >= len(data):
        return address, []
    tags, i = _read_str(data, i)
    args = []
    for t in tags[1:]:
        if t == "i":
            args.append(struct.unpack(">i", data[i:i + 4])[0]); i += 4
        elif t == "f":
            args.append(struct.unpack(">f", data[i:i + 4])[0]); i += 4
        elif t == "s":
            s, i = _read_str(data, i); args.append(s)
        elif t == "b":
            n = struct.unpack(">i", data[i:i + 4])[0]; i += 4
            args.append(data[i:i + n]); i += n + (4 - n % 4) % 4
    return address, args


# ------------------------------------------------- conversões de valor da X32
def fader_to_db(f: float) -> float:
    """Valor de fader X32 (0..1) -> dB. 0.75 = 0 dB, 1.0 = +10 dB."""
    if f <= 0:
        return -math.inf
    if f >= 0.5:
        return f * 40.0 - 30.0
    if f >= 0.25:
        return f * 80.0 - 50.0
    if f >= 0.0625:
        return f * 160.0 - 70.0
    return f * 480.0 - 90.0


def db_to_fader(db: float) -> float:
    if db is None or db == -math.inf or db <= -90:
        return 0.0
    db = min(db, 10.0)
    if db >= -10:
        f = (db + 30.0) / 40.0
    elif db >= -30:
        f = (db + 50.0) / 80.0
    elif db >= -60:
        f = (db + 70.0) / 160.0
    else:
        f = (db + 90.0) / 480.0
    # a X32 trabalha com 1024 passos no fader
    return round(max(0.0, min(1.0, f)) * 1023) / 1023


def freq_to_f(hz: float) -> float:          # EQ: 20 Hz .. 20 kHz (log)
    hz = max(20.0, min(20000.0, hz))
    return math.log(hz / 20.0) / math.log(1000.0)


def gain_to_f(db: float) -> float:          # EQ: -15 .. +15 dB
    return (max(-15.0, min(15.0, db)) + 15.0) / 30.0


def q_to_f(q: float) -> float:              # EQ: Q 10 .. 0.3 (log)
    q = max(0.3, min(10.0, q))
    return math.log(q / 10.0) / math.log(0.3 / 10.0)


EQ_TYPES = {"lcut": 0, "lshv": 1, "peq": 2, "veq": 3, "hshv": 4, "hcut": 5}
COMP_RATIOS = [1.1, 1.3, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 7.0, 10.0, 20.0, 100.0]


def ratio_index(r: float) -> int:
    return min(range(len(COMP_RATIOS)), key=lambda k: abs(COMP_RATIOS[k] - r))


# --------------------------------------------------------------- o driver
class X32:
    PORT = 10023

    def __init__(self, ip: str, dry_run: bool = False):
        self.ip = ip
        self.desk_info = {}
        # medidores: níveis lineares (1.0 = 0 dBFS) de canais e aux in
        self.meters = {"ch": [0.0] * 32, "auxin": [0.0] * 8}
        self.meters_t = 0.0
        self.meters_count = 0       # pacotes recebidos (diagnóstico)
        self.meters_src = ""
        self.dry_run = dry_run
        self.state = {}               # último valor conhecido de cada endereço
        self.connected = False
        self.last_rx = 0.0
        self._listeners = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.sock = None
        if not dry_run:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.bind(("", 0))
            self.sock.settimeout(0.5)

    # ---- ciclo de vida
    def start(self):
        if self.dry_run:
            self.connected = True
            log.info("X32 em modo simulação (dry_run) — nada é enviado à mesa")
            return
        threading.Thread(target=self._rx_loop, daemon=True).start()
        threading.Thread(target=self._keepalive_loop, daemon=True).start()

    def stop(self):
        self._stop.set()

    def on_change(self, fn):
        self._listeners.append(fn)

    # ---- envio / leitura
    def send(self, address: str, *args):
        if args:
            self.state[address] = args[0]
        if self.dry_run:
            log.debug("OSC -> %s %s", address, args)
            return
        try:
            self.sock.sendto(osc_encode(address, *args), (self.ip, self.PORT))
        except OSError as e:
            log.warning("falha ao enviar OSC %s: %s", address, e)

    def query(self, address: str, timeout: float = 0.6):
        """Pergunta um valor à mesa e espera a resposta."""
        if self.dry_run:
            return self.state.get(address)
        old_t = self.last_rx
        self.state.pop("__q__" + address, None)
        self.send(address)
        t0 = time.time()
        while time.time() - t0 < timeout:
            if ("__q__" + address) in self.state:
                return self.state[address]
            time.sleep(0.01)
        return self.state.get(address)

    def _rx_loop(self):
        while not self._stop.is_set():
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                if time.time() - self.last_rx > 12:
                    self.connected = False
                continue
            except OSError:
                time.sleep(0.5)
                continue
            try:
                addr, args = osc_decode(data)
            except Exception:
                continue
            self.last_rx = time.time()
            self.connected = True
            if addr in ("/meters/0", "/meters/1"):
                if args and isinstance(args[0], (bytes, bytearray)):
                    self._parse_meters(addr, args[0])
                continue
            if addr in ("/xinfo", "/info", "/status"):
                self.state[addr] = args
                if addr == "/xinfo" and len(args) >= 3:
                    self.desk_info = {"name": args[1], "model": args[2],
                                      "version": args[3] if len(args) > 3 else ""}
                continue
            if args:
                self.state[addr] = args[0]
                self.state["__q__" + addr] = True
                for fn in self._listeners:
                    try:
                        fn(addr, args[0])
                    except Exception as e:
                        log.debug("listener: %s", e)

    def _keepalive_loop(self):
        while not self._stop.is_set():
            self.send("/xremote")
            self.send("/xinfo")
            # assina os medidores (a mesa manda ~20x/s por 10 s; renovamos a cada 8 s)
            self.send("/meters", "/meters/0")
            self.send("/meters", "/meters/1")
            self._stop.wait(8.0)

    def _parse_meters(self, addr, blob):
        """Blob da X32: int32 (little-endian) com a quantidade, depois floats little-endian."""
        if len(blob) < 8:
            return
        n = struct.unpack("<i", blob[:4])[0]
        n = max(0, min(n, (len(blob) - 4) // 4))
        vals = struct.unpack(f"<{n}f", blob[4:4 + 4 * n])
        if addr == "/meters/1" and n >= 32:
            self.meters["ch"] = list(vals[:32])            # 32 canais de entrada
            self.meters_src = "/meters/1"
        elif addr == "/meters/0" and n >= 40:
            if self.meters_src != "/meters/1":
                self.meters["ch"] = list(vals[:32])
                self.meters_src = "/meters/0"
            self.meters["auxin"] = list(vals[32:40])      # aux in 1-8
        self.meters_t = time.time()
        self.meters_count += 1

    def meter_db(self, path):
        """Nível em dBFS do medidor do canal (None se não houver medidor recente)."""
        if time.time() - self.meters_t > 2.0:
            return None
        try:
            kind, n = path.strip("/").split("/")
            v = self.meters[kind][int(n) - 1]
        except (KeyError, ValueError, IndexError):
            return None
        return 20 * math.log10(v) if v > 1e-6 else -120.0

    # ---- endereços amigáveis
    @staticmethod
    def strip_path(kind: str, n=None) -> str:
        """kind: ch, auxin, fxrtn, bus, mtx, main, mono, dca"""
        if kind == "main":
            return "/main/st"
        if kind == "mono":
            return "/main/m"
        if kind == "dca":
            return f"/dca/{int(n)}"
        return f"/{kind}/{int(n):02d}"

    # faders e mutes ---------------------------------------------------------
    def set_on(self, path: str, on: bool):
        if path.startswith("/dca/"):
            self.send(f"{path}/on", 1 if on else 0)
        else:
            self.send(f"{path}/mix/on", 1 if on else 0)

    def get_on(self, path: str):
        key = f"{path}/on" if path.startswith("/dca/") else f"{path}/mix/on"
        v = self.state.get(key)
        return None if v is None else bool(v)

    def fader_addr(self, path: str) -> str:
        return f"{path}/fader" if path.startswith("/dca/") else f"{path}/mix/fader"

    def set_fader_db(self, path: str, db: float):
        self.send(self.fader_addr(path), float(db_to_fader(db)))

    def get_fader_db(self, path: str):
        v = self.state.get(self.fader_addr(path))
        return None if v is None else fader_to_db(v)

    def set_mute_group(self, n: int, muted: bool):
        self.send(f"/config/mute/{int(n)}", 1 if muted else 0)

    # EQ ---------------------------------------------------------------------
    def set_eq(self, path: str, bands: list, enabled: bool = True):
        """bands: [{"type":"peq","freq":250,"gain":-2,"q":1.4}, ...] (banda 1 primeiro)"""
        for i, b in enumerate(bands, start=1):
            base = f"{path}/eq/{i}"
            self.send(f"{base}/type", EQ_TYPES[b.get("type", "peq").lower()])
            self.send(f"{base}/f", float(freq_to_f(b["freq"])))
            self.send(f"{base}/g", float(gain_to_f(b.get("gain", 0.0))))
            self.send(f"{base}/q", float(q_to_f(b.get("q", 0.7))))
        self.send(f"{path}/eq/on", 1 if enabled else 0)

    # Compressor ------------------------------------------------------------
    def set_comp(self, path: str, thr_db: float, ratio: float, attack_ms: float = 10,
                 release_ms: float = 150, knee: int = 2, makeup_db: float = 0,
                 enabled: bool = True):
        d = f"{path}/dyn"
        self.send(f"{d}/mode", 0)  # COMP
        self.send(f"{d}/thr", float((max(-60, min(0, thr_db)) + 60) / 60))
        self.send(f"{d}/ratio", ratio_index(ratio))
        self.send(f"{d}/attack", float(max(0, min(120, attack_ms)) / 120))
        rel = max(5.0, min(4000.0, release_ms))
        self.send(f"{d}/release", float(math.log(rel / 5.0) / math.log(4000.0 / 5.0)))
        self.send(f"{d}/knee", float(max(0, min(5, knee)) / 5))
        self.send(f"{d}/mgain", float(max(0, min(24, makeup_db)) / 24))
        self.send(f"{d}/on", 1 if enabled else 0)

    # Filtro passa-altas e gate (só canais /ch/xx) -----------------------------
    def set_hpf(self, path: str, hz):
        if hz is None:
            self.send(f"{path}/preamp/hpon", 0)
            return
        hz = max(20.0, min(400.0, float(hz)))
        self.send(f"{path}/preamp/hpf", float(math.log(hz / 20.0) / math.log(20.0)))
        self.send(f"{path}/preamp/hpon", 1)

    def set_gate(self, path: str, g):
        if not g:
            self.send(f"{path}/gate/on", 0)
            return
        d = f"{path}/gate"
        self.send(f"{d}/mode", 3)  # GATE
        self.send(f"{d}/thr", float((max(-80, min(0, g["thr"])) + 80) / 80))
        self.send(f"{d}/range", float((max(3, min(60, g.get("range", 20))) - 3) / 57))
        self.send(f"{d}/attack", float(max(0, min(120, g.get("attack", 0))) / 120))
        hold = max(0.02, min(2000.0, g.get("hold", 50)))
        self.send(f"{d}/hold", float(math.log(hold / 0.02) / math.log(2000 / 0.02)))
        rel = max(5.0, min(4000.0, g.get("release", 150)))
        self.send(f"{d}/release", float(math.log(rel / 5.0) / math.log(4000.0 / 5.0)))
        self.send(f"{d}/on", 1)

    # "foto" do processamento de um canal (para Desfazer e Meus presets) ------
    PROC_KEYS = (["preamp/hpon", "preamp/hpf", "eq/on"]
                 + [f"eq/{b}/{p}" for b in range(1, 5) for p in ("type", "f", "g", "q")]
                 + [f"dyn/{p}" for p in ("on", "mode", "thr", "ratio", "knee", "mgain", "attack", "hold", "release")]
                 + [f"gate/{p}" for p in ("on", "mode", "thr", "range", "attack", "hold", "release")])
    _INT_SUFFIX = ("/type", "/on", "/hpon", "/mode", "/ratio")

    def proc_keys(self, path):
        if path.startswith("/ch/"):
            return self.PROC_KEYS
        return [k for k in self.PROC_KEYS if k.startswith("eq/")]   # aux in: só EQ

    def proc_snapshot(self, path: str, wait: float = 0.6) -> dict:
        keys = self.proc_keys(path)
        if not self.dry_run:
            for k in keys:
                self.state.pop("__q__" + f"{path}/{k}", None)
                self.send(f"{path}/{k}")
                time.sleep(0.002)
            t0 = time.time()
            while time.time() - t0 < wait:
                if all(("__q__" + f"{path}/{k}") in self.state for k in keys):
                    break
                time.sleep(0.02)
        return {k: self.state[f"{path}/{k}"] for k in keys if f"{path}/{k}" in self.state}

    def proc_restore(self, path: str, snap: dict):
        for k, v in snap.items():
            v = int(v) if k.endswith(self._INT_SUFFIX) else float(v)
            self.send(f"{path}/{k}", v)

    # nomes / varredura da mesa ------------------------------------------------
    @staticmethod
    def all_strips():
        """Todos os canais da X32: (path, tipo, número, nome padrão)."""
        out = []
        for kind, count, label in (("ch", 32, "Ch"), ("auxin", 8, "Aux In"), ("fxrtn", 8, "FX Ret"),
                                   ("bus", 16, "Bus"), ("mtx", 6, "Mtx"), ("dca", 8, "DCA")):
            for n in range(1, count + 1):
                out.append((X32.strip_path(kind, n), kind, n, f"{label} {n}"))
        out.append(("/main/st", "main", 0, "Main LR"))
        out.append(("/main/m", "mono", 0, "Mono"))
        return out

    def name_of(self, path: str):
        return self.state.get(f"{path}/config/name") or None

    def color_of(self, path: str):
        return self.state.get(f"{path}/config/color")

    def scan(self):
        """Pergunta nome, cor, fader e mute de todos os canais (respostas chegam no _rx_loop)."""
        if self.dry_run:
            self._fake_desk()
            return
        for _round in range(2):          # 2ª rodada pega o que se perdeu no UDP
            for path, kind, n, _ in self.all_strips():
                keys = [f"{path}/config/name", f"{path}/config/color", self.fader_addr(path),
                        f"{path}/on" if kind == "dca" else f"{path}/mix/on"]
                for k in keys:
                    if _round == 1 and k in self.state:
                        continue
                    self.send(k)
                    time.sleep(0.003)
            time.sleep(0.5)

    def _fake_desk(self):
        names = ["Bumbo", "Caixa", "Hi-hat", "Tom 1", "Tom 2", "Surdo", "OH L", "OH R",
                 "Baixo", "Guitarra", "Violão", "Teclado L", "Teclado R", "Vocal 1", "Vocal 2",
                 "Vocal 3", "Pregador", "Bastão", "Vocal 4", "Back 1", "Back 2", "", "", "",
                 "", "", "", "", "", "", "Amb L", "Amb R"]
        for path, kind, n, _ in self.all_strips():
            if kind == "ch":
                name = names[n - 1]
            elif kind == "auxin" and n <= 2:
                name = ["PC L", "PC R"][n - 1]
            else:
                name = ""
            self.state.setdefault(f"{path}/config/name", name)
            self.state.setdefault(f"{path}/config/color", (n % 7) + 1)
            self.state.setdefault(self.fader_addr(path), 0.75 if kind in ("ch", "auxin", "main", "dca") else 0.0)
            self.state.setdefault(f"{path}/on" if kind == "dca" else f"{path}/mix/on", 1)

    @staticmethod
    def discover(timeout: float = 1.5):
        """Procura mesas X32/M32 na rede (broadcast /xinfo). Retorna [{ip,name,model,version}]."""
        found = {}
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.3)
        try:
            s.bind(("", 0))
            for target in ("255.255.255.255", "<broadcast>"):
                try:
                    s.sendto(osc_encode("/xinfo"), (target, X32.PORT))
                except OSError:
                    pass
            t0 = time.time()
            while time.time() - t0 < timeout:
                try:
                    data, (ip, _) = s.recvfrom(2048)
                    a, args = osc_decode(data)
                    if a == "/xinfo":
                        found[ip] = {"ip": ip, "name": args[1] if len(args) > 1 else "",
                                     "model": args[2] if len(args) > 2 else "",
                                     "version": args[3] if len(args) > 3 else ""}
                except socket.timeout:
                    continue
        finally:
            s.close()
        return list(found.values())

    def pull_initial_state(self, paths):
        """Lê fader e mute dos canais usados para a tela mostrar o estado real."""
        for p in paths:
            self.query(self.fader_addr(p), timeout=0.3)
            self.query(f"{p}/on" if p.startswith("/dca/") else f"{p}/mix/on", timeout=0.3)
