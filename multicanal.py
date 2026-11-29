"""
Captura de vários canais da placa USB da X32 (X-UF / X-USB) ao mesmo tempo.

A placa leva até 32 canais para o PC. O par 1/2 continua com o Main para o OBS;
os outros canais da placa são ligados (em Routing → Card Output, na mesa da
transmissão) aos canais da mesa, antes do fader. Este módulo abre esses canais
e entrega o áudio para quem pediu (gravação multipista e detector de voz).

No Windows o driver pode mostrar a placa de dois jeitos, e os dois funcionam:
  - um dispositivo só, com 32 entradas (ASIO ou driver multicanal);
  - vários dispositivos de 2 entradas: "X_UF Wave In 01/02", "03/04", ... "31/32".

O mapa "canal da placa -> canal da mesa" fica em config["multicanal"]["mapa"]:
  [{"placa": "9-16", "canais": "ch:1-8"}, {"placa": "17-24", "canais": "ch:9-16"}, ...]
"""
import logging
import re
import threading
import time

import numpy as np

log = logging.getLogger("multicanal")

DEFAULTS = {
    "device": "X_UF",            # parte do nome da placa
    "samplerate": 48000,
    "mapa": [
        {"placa": "9-16", "canais": "ch:1-8"},
        {"placa": "17-24", "canais": "ch:9-16"},
        {"placa": "25-32", "canais": "ch:25-32"},
    ],
}

_PAIR_RE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})")


def parse_range(txt):
    """'9-16' -> [9..16]; '9,10,12' -> [9, 10, 12]."""
    out = []
    for part in str(txt).replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def build_map(mapa):
    """Lista de entradas do config -> {canal_da_placa: path_da_mesa} (ex.: {9: '/ch/01'})."""
    from engine import parse_strips
    out = {}
    for item in mapa or []:
        cards = parse_range(item.get("placa", ""))
        strips = [p for p in parse_strips([item.get("canais", "")]) if isinstance(p, str)]
        if len(cards) != len(strips):
            raise ValueError(f"mapa: placa {item.get('placa')} tem {len(cards)} canais, "
                             f"mas {item.get('canais')} tem {len(strips)}")
        for c, p in zip(cards, strips):
            if not 1 <= c <= 32:
                raise ValueError(f"canal da placa {c} fora de 1-32")
            out[c] = p
    return out


def _key(t):
    return "".join(ch for ch in str(t).lower() if ch.isalnum())


def plan_streams(devices, dev_key, wanted):
    """Decide quais dispositivos abrir para ter os canais da placa pedidos.

    devices: lista de dicts como sd.query_devices() (name, max_input_channels, index)
    Retorna [(index_do_dispositivo, nome, {canal_da_placa: coluna_no_stream})], e a
    lista de canais que não foram encontrados.
    """
    k = _key(dev_key)
    cands = [d for d in devices if k in _key(d["name"]) and d["max_input_channels"] > 0]
    wanted = sorted(set(wanted))
    # 1) um dispositivo com entradas suficientes (ASIO / multicanal)
    multi = [d for d in cands if d["max_input_channels"] >= max(wanted)
             and not _PAIR_RE.search(d["name"])]
    if multi:
        d = max(multi, key=lambda d: d["max_input_channels"])
        return [(d["index"], d["name"], {c: c - 1 for c in wanted})], []
    # 2) pares "NN/MM"
    plan, found = {}, set()
    for d in cands:
        m = _PAIR_RE.search(d["name"])
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        cols = {c: c - a for c in wanted if a <= c <= b and c - a < d["max_input_channels"]}
        cols = {c: i for c, i in cols.items() if c not in found}
        if cols:
            plan.setdefault(d["index"], (d["name"], {}))[1].update(cols)
            found.update(cols)
    missing = [c for c in wanted if c not in found]
    return [(i, n, cols) for i, (n, cols) in plan.items()], missing


class CardCapture:
    """Abre os canais da placa e entrega blocos de áudio aos assinantes.

    Assinante: fn(blocks) onde blocks = {canal_da_placa: np.ndarray float32 (n,)}.
    Cada dispositivo chama os assinantes com os seus canais (podem chegar em
    chamadas separadas quando a placa aparece como vários pares).
    """

    def __init__(self, cfg, x32=None, simulate=False):
        for k, v in DEFAULTS.items():
            cfg.setdefault(k, v if not isinstance(v, list) else [dict(i) for i in v])
        self.cfg = cfg
        self.x32 = x32
        self.simulate = simulate
        self.fs = int(cfg.get("samplerate", 48000))
        self.lock = threading.RLock()
        self._subs = {}            # nome -> (fn, set de canais da placa)
        self._streams = []
        self._sim_stop = None
        self.running = False
        self.error = ""
        self.devices_used = []
        self.missing = []
        self.external = False      # True: o áudio vem de uma gravação (reproducao.Player)
        self.override_map = None   # na reprodução, o mapa é o da gravação

    # ---------------------------------------------------------------- mapa
    def card_map(self):
        if self.override_map is not None:
            return dict(self.override_map)
        return build_map(self.cfg.get("mapa"))

    def strip_of(self, card_ch):
        return self.card_map().get(card_ch)

    def card_of(self, path):
        for c, p in self.card_map().items():
            if p == path:
                return c
        return None

    # ---------------------------------------------------------------- assinantes
    def subscribe(self, name, fn, card_channels):
        with self.lock:
            self._subs[name] = (fn, set(card_channels))
            self._restart()

    def unsubscribe(self, name):
        with self.lock:
            if self._subs.pop(name, None) is not None:
                self._restart()

    def _wanted(self):
        s = set()
        for _, chans in self._subs.values():
            s |= chans
        return s

    def _dispatch(self, blocks):
        for fn, chans in list(self._subs.values()):
            mine = {c: b for c, b in blocks.items() if c in chans}
            if mine:
                try:
                    fn(mine)
                except Exception as e:
                    log.warning("assinante do áudio multicanal: %s", e)

    # ---------------------------------------------------------------- streams
    def _stop_all(self):
        for s in self._streams:
            try:
                s.stop(); s.close()
            except Exception:
                pass
        self._streams = []
        if self._sim_stop:
            self._sim_stop.set()
            self._sim_stop = None
        self.running = False
        self.devices_used = []

    def _restart(self):
        self._stop_all()
        wanted = self._wanted()
        self.missing = []
        if not wanted:
            self.error = ""
            return
        if self.external:
            self.running, self.error, self.devices_used = True, "", ["gravação"]
            return
        if self.simulate:
            self._start_sim(wanted)
            return
        try:
            import sounddevice as sd
        except Exception as e:
            self.error = f"sounddevice indisponível: {e}"
            return
        devs = [dict(d, index=i) for i, d in enumerate(sd.query_devices())]
        plan, missing = plan_streams(devs, self.cfg.get("device", "X_UF"), wanted)
        self.missing = missing
        if not plan:
            self.error = (f"placa '{self.cfg.get('device')}' não encontrada com os canais "
                          f"{min(wanted)}-{max(wanted)}. Veja Configurar → Gravação multipista.")
            log.error(self.error)
            return
        errors = []
        for idx, name, cols in plan:
            try:
                nch = max(cols.values()) + 1

                def cb(indata, frames, t, status, cols=cols):
                    self._dispatch({c: indata[:, i].copy() for c, i in cols.items()})

                st = sd.InputStream(device=idx, channels=nch, samplerate=self.fs,
                                    blocksize=int(self.fs * 0.032), dtype="float32", callback=cb)
                st.start()
                self._streams.append(st)
                self.devices_used.append(name)
            except Exception as e:
                errors.append(f"{name}: {e}")
        self.running = bool(self._streams)
        self.error = "; ".join(errors)
        if missing:
            self.error = (self.error + "; " if self.error else "") + \
                f"canais da placa não encontrados: {', '.join(map(str, missing))}"
        log.info("áudio multicanal: %d dispositivo(s), %d canais", len(self._streams), len(wanted) - len(missing))

    def _start_sim(self, wanted):
        """Modo treino: ruído em cada canal, no nível do medidor (simulado) do canal da mesa."""
        stop = threading.Event()
        self._sim_stop = stop
        cmap = self.card_map()
        n = int(self.fs * 0.032)
        rng = np.random.default_rng(3)

        def loop():
            while not stop.is_set():
                t0 = time.time()
                blocks = {}
                for c in wanted:
                    p = cmap.get(c)
                    db = self.x32.meter_db(p) if (self.x32 and p) else None
                    g = 10 ** ((db if db is not None else -90) / 20)
                    blocks[c] = (rng.standard_normal(n) * g * 0.5).astype(np.float32)
                self._dispatch(blocks)
                stop.wait(max(0.0, n / self.fs - (time.time() - t0)))

        threading.Thread(target=loop, daemon=True).start()
        self.running = True
        self.error = ""
        self.devices_used = ["simulação"]

    def snapshot(self):
        try:
            cmap = self.card_map()
            map_error = ""
        except Exception as e:
            cmap, map_error = {}, str(e)
        from engine import strip_to_spec
        return {"running": self.running, "error": self.error or map_error,
                "devices": self.devices_used, "missing": self.missing,
                "device": self.cfg.get("device"), "mapa": self.cfg.get("mapa"),
                "canais": {str(c): strip_to_spec(p) for c, p in sorted(cmap.items())}}
