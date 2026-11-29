"""Testes rápidos: python -m pytest tests  (ou python tests/test_basico.py)"""
import math
import os
import socket
import sys
import threading
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from x32 import X32, osc_encode, osc_decode, fader_to_db, db_to_fader, freq_to_f, q_to_f  # noqa
from loudness import LoudnessMeter  # noqa
from engine import parse_strips  # noqa


def test_osc_roundtrip():
    msg = osc_encode("/ch/01/mix/fader", 0.75)
    assert len(msg) % 4 == 0
    addr, args = osc_decode(msg)
    assert addr == "/ch/01/mix/fader" and abs(args[0] - 0.75) < 1e-6
    addr, args = osc_decode(osc_encode("/ch/05/mix/on", 0, "x"))
    assert args == [0, "x"]


def test_fader_curve():
    assert abs(fader_to_db(0.75)) < 1e-9
    assert abs(fader_to_db(1.0) - 10) < 1e-9
    for db in [-80, -50, -25, -10, -3.5, 0, 4, 10]:
        assert abs(fader_to_db(db_to_fader(db)) - db) < 0.5, db
    assert db_to_fader(-math.inf) == 0.0


def test_eq_maps():
    assert abs(freq_to_f(20)) < 1e-9 and abs(freq_to_f(20000) - 1) < 1e-9
    assert abs(q_to_f(10)) < 1e-9 and abs(q_to_f(0.3) - 1) < 1e-9


def test_parse_strips():
    assert parse_strips(["ch:1-3", "dca:2", "main", "mg:4"]) == ["/ch/01", "/ch/02", "/ch/03", "/dca/2", "/main/st", ("mg", 4)]


def _sine(db, secs=10, fs=48000, f=997):
    t = np.arange(int(secs * fs)) / fs
    s = 10 ** (db / 20) * np.sin(2 * np.pi * f * t)
    return np.stack([s, s], axis=1)


def test_lufs_reference():
    # EBU Tech 3341: seno 1 kHz -20 dBFS em L e R = -20 LUFS (±0.1)
    m = LoudnessMeter(48000, 2)
    x = _sine(-20)
    for i in range(0, len(x), 2400):
        m.process(x[i:i + 2400])
    assert abs(m.short_term() + 20) < 0.15, m.short_term()
    assert abs(m.momentary() + 20) < 0.15
    assert abs(m.integrated() + 20) < 0.15
    # um canal só, 0 dBFS -> -3.01 LUFS
    m2 = LoudnessMeter(48000, 2)
    x = _sine(0, secs=4)
    x[:, 1] = 0
    m2.process(x)
    assert abs(m2.short_term() + 3.01) < 0.15, m2.short_term()


def test_x32_driver_with_fake_desk():
    """Sobe uma 'X32 falsa' em UDP local e confere o que o driver envia."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    got = []

    def desk():
        srv.settimeout(0.2)
        t0 = time.time()
        while time.time() - t0 < 2:
            try:
                data, addr = srv.recvfrom(4096)
            except socket.timeout:
                continue
            a, args = osc_decode(data)
            got.append((a, args))
            if a == "/ch/17/mix/fader" and not args:           # pergunta -> resposta
                srv.sendto(osc_encode("/ch/17/mix/fader", 0.5), addr)

    th = threading.Thread(target=desk, daemon=True)
    th.start()
    x = X32("127.0.0.1")
    x.PORT = port
    x.start()
    x.set_on("/ch/01", False)
    x.set_fader_db("/main/st", -6)
    v = x.query("/ch/17/mix/fader")
    th.join()
    addrs = [a for a, _ in got]
    assert "/xremote" in addrs
    assert ("/ch/01/mix/on", [0]) in got
    assert abs(v - 0.5) < 1e-6
    assert abs(fader_to_db(x.state["/ch/17/mix/fader"]) + 10) < 1e-6


# ---------------------------------------------------------------- OBS falso
def _fake_obs_server(password, filters):
    """Servidor obs-websocket v5 mínimo (com senha) para testar o cliente de verdade."""
    import base64, hashlib, json, struct, os as _os
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0)); srv.listen(1)
    port = srv.getsockname()[1]
    salt, chal = "sal123", "desafio456"

    def recv_frame(c):
        def ex(n):
            b = b""
            while len(b) < n:
                b += c.recv(n - len(b))
            return b
        b0, b1 = ex(2); n = b1 & 0x7F
        if n == 126: n = struct.unpack(">H", ex(2))[0]
        elif n == 127: n = struct.unpack(">Q", ex(8))[0]
        m = ex(4); data = bytes(x ^ m[i % 4] for i, x in enumerate(ex(n)))
        return json.loads(data)

    def send(c, obj):
        d = json.dumps(obj).encode(); h = bytes([0x81])
        h += bytes([len(d)]) if len(d) < 126 else bytes([126]) + struct.pack(">H", len(d))
        c.sendall(h + d)

    def run():
        c, _ = srv.accept()
        req = b""
        while b"\r\n\r\n" not in req:
            req += c.recv(1024)
        key = [l.split(b": ")[1] for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0]
        acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")
        send(c, {"op": 0, "d": {"rpcVersion": 1, "authentication": {"salt": salt, "challenge": chal}}})
        ident = recv_frame(c)
        secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
        good = base64.b64encode(hashlib.sha256((secret + chal).encode()).digest()).decode()
        if ident["d"].get("authentication") != good:
            c.close(); return
        send(c, {"op": 2, "d": {"negotiatedRpcVersion": 1}})
        while True:
            try:
                m = recv_frame(c)
            except Exception:
                return
            d = m["d"]; rt = d["requestType"]; rd = d.get("requestData", {})
            key = (rd.get("sourceName"), rd.get("filterName"))
            ok, data, code = True, {}, 100
            if rt == "GetInputList":
                data = {"inputs": [{"inputName": "Mesa X-USB"}, {"inputName": "Cam"}]}
            elif rt == "GetInputVolume":
                ok = rd["inputName"] != "Cam"; code = 604 if not ok else 100
            elif rt == "GetSourceFilter":
                if key in filters: data = filters[key]
                else: ok, code = False, 600
            elif rt == "CreateSourceFilter":
                filters[key] = {"filterEnabled": True, "filterKind": rd["filterKind"], "filterSettings": rd["filterSettings"]}
            elif rt == "SetSourceFilterEnabled":
                filters[key]["filterEnabled"] = rd["filterEnabled"]
            elif rt == "SetSourceFilterSettings":
                filters[key]["filterSettings"].update(rd["filterSettings"])
            elif rt == "GetSourceFilterList":
                data = {"filters": [dict(filterName=k[1], **v) for k, v in filters.items()]}
            send(c, {"op": 7, "d": {"requestType": rt, "requestId": d["requestId"],
                                    "requestStatus": {"result": ok, "code": code}, "responseData": data}})

    threading.Thread(target=run, daemon=True).start()
    return port


def test_obs_protection_with_fake_obs():
    from obs_client import OBS, LIMITER_NAME
    filters = {}
    port = _fake_obs_server("segredo", filters)
    o = OBS("127.0.0.1", port, "segredo")
    o.start()
    for _ in range(50):
        if o.connected: break
        time.sleep(0.05)
    assert o.connected, o.last_error
    assert o.audio_inputs() == ["Mesa X-USB"]
    assert o.ensure_filter("Mesa X-USB", LIMITER_NAME, "limiter_filter", {"threshold": -1.0, "release": 60}) is True
    assert filters[("Mesa X-USB", LIMITER_NAME)]["filterKind"] == "limiter_filter"
    # alguém desligou o filtro no OBS -> o programa liga de novo
    filters[("Mesa X-USB", LIMITER_NAME)]["filterEnabled"] = False
    assert o.ensure_filter("Mesa X-USB", LIMITER_NAME, "limiter_filter", {"threshold": -1.0, "release": 60}) is True
    assert filters[("Mesa X-USB", LIMITER_NAME)]["filterEnabled"] is True
    # já está certo -> não mexe
    assert o.ensure_filter("Mesa X-USB", LIMITER_NAME, "limiter_filter", {"threshold": -1.0, "release": 60}) is False



def _sim_engine(tmpdir):
    import json, shutil
    from engine import Engine
    cfgp = os.path.join(tmpdir, "config.json")
    shutil.copy(os.path.join(os.path.dirname(__file__), "..", "config.exemplo.json"), cfgp)
    cfg = json.load(open(cfgp, encoding="utf-8"))
    cfg["x32"]["dry_run"] = True
    cfg["audio"]["enabled"] = False
    cfg["obs"]["enabled"] = False
    e = Engine(cfg, cfgp)
    e.x32._fake_desk()
    return e


def test_channel_presets_library_valid():
    import json
    lib = json.load(open(os.path.join(os.path.dirname(__file__), "..", "presets_canais.json"), encoding="utf-8"))
    ids = set()
    from x32 import EQ_TYPES
    for c in lib["categorias"]:
        for p in c["presets"]:
            assert p["id"] not in ids, p["id"]; ids.add(p["id"])
            assert len(p["eq"]) == 4, p["id"]
            for t, f, g, q in p["eq"]:
                assert t in EQ_TYPES and 20 <= f <= 20000 and -15 <= g <= 15 and 0.3 <= q <= 10, p["id"]
            assert p["hpf"] is None or 20 <= p["hpf"] <= 400
            if p["comp"]:
                assert -60 <= p["comp"]["thr"] <= 0
    assert len(ids) >= 40, len(ids)


def test_apply_undo_and_suggest():
    import tempfile
    from x32 import fader_to_db
    with tempfile.TemporaryDirectory() as d:
        e = _sim_engine(d)
        x = e.x32
        # estado "antes": EQ banda 1 ganho 0 dB
        x.send("/ch/01/eq/1/g", 0.5); x.send("/ch/01/preamp/hpon", 0)
        e.apply_channel_preset("/ch/01", "bumbo")
        assert x.state["/ch/01/preamp/hpon"] == 1
        assert abs(x.state["/ch/01/eq/1/g"] - (3 + 15) / 30) < 1e-6        # +3 dB em 60 Hz
        assert x.state["/ch/01/gate/on"] == 1 and x.state["/ch/01/dyn/on"] == 1
        assert x.state["/ch/01/dyn/ratio"] == 6                              # 4:1
        e.undo_channel("/ch/01")
        assert abs(x.state["/ch/01/eq/1/g"] - 0.5) < 1e-6 and x.state["/ch/01/preamp/hpon"] == 0
        # aux in: só EQ
        e.apply_channel_preset("/auxin/01", "playback")
        assert "/auxin/01/preamp/hpon" not in x.state
        # sugestão pelos nomes da mesa simulada
        sug = {s["name"]: s["preset"] for s in e.suggest_presets()}
        assert sug["Bumbo"] == "bumbo" and sug["Caixa"] == "caixa" and sug["Hi-hat"] == "hihat"
        assert sug["OH L"] == "overhead" and sug["Baixo"] == "baixo_di" and sug["Violão"] == "violao_di"
        assert sug["Pregador"] == "pregador_m" and sug["Teclado L"] == "teclado" and sug["Vocal 2"] == "back"
        assert sug["Amb L"] == "ambiencia" and sug["PC L"] == "playback" and sug["Tom 1"] == "tons"
        # meu preset: salva o canal 2 e aplica no 3
        e.apply_channel_preset("/ch/02", "caixa")
        pid = e.save_user_preset("/ch/02", "Minha caixa")
        e.apply_channel_preset("/ch/03", pid)
        assert x.state["/ch/03/eq/2/g"] == x.state["/ch/02/eq/2/g"]
        assert os.path.exists(os.path.join(d, "presets_meus.json"))
        print("   sugestões:", sug)



def test_automix_duck_balance_share_release():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        e = _sim_engine(d)
        x, am = e.x32, e.automix
        am.cfg.update({"balance_groups": ["banda", "vozes"],
                       "duck_rules": [{"when": "vozes", "duck": ["banda"], "db": 3}],
                       "share_channels": ["ch:17", "ch:18"], "enabled": True,
                       "targets": {}})
        lv = {n: -90.0 for n in range(1, 33)}
        clock = [0]
        sing = [False]
        def feed(n_ticks):
            for _ in range(n_ticks):
                clock[0] += 1
                cur = dict(lv)
                if sing[0]:      # frases de 3 s com 1,5 s de pausa (vazamento a -42)
                    for n in range(13, 17):
                        cur[n] = -15.0 if (clock[0] % 90) < 60 else -42.0
                x.meters["ch"] = [10 ** (cur[n] / 20) for n in range(1, 33)]
                x.meters_t = time.time()
                am.tick()
        # banda tocando, vozes só com vazamento, pregador 17 falando
        for n in range(1, 13): lv[n] = -18.0
        for n in range(13, 17): lv[n] = -42.0
        lv[17], lv[18] = -15.0, -50.0
        feed(120)
        assert am.group_active["banda"] and not am.group_active["vozes"]
        assert abs(am.duck_offset["banda"]) < 0.1
        assert am.share_offset["/ch/17"] > -0.5 and am.share_offset["/ch/18"] < -10   # mic parado abaixa
        # vozes entram -> banda abaixa ~3 dB
        sing[0] = True
        clock[0] = 0
        feed(40)
        assert am.group_active["vozes"] and am.duck_offset["banda"] < -2.7
        assert x.get_fader_db("/ch/05") < -2.5
        # aprender e depois a banda sobe 4 dB -> equilíbrio corrige
        am.learn(); feed(30)                       # junta amostras durante o aprendizado
        am.learning_until = time.time() - 0.01; feed(1)
        assert set(am.cfg["targets"]) == {"banda", "vozes"}
        for n in range(1, 13): lv[n] = -14.0
        feed(1200)                      # 60 s simulados
        assert am.bal_offset["banda"] < -1.0 and am.bal_offset["vozes"] > 1.0
        # operador mexe no fader do canal 5 na mesa: vira a nova base
        x.state["/ch/05/mix/fader"] = 0.5     # -10 dB
        feed(2)
        assert abs(am.base["/ch/05"] - (-10 - am.ch_offset["/ch/05"])) < 1.0
        # desligar devolve tudo para a base
        am.cfg["enabled"] = False
        feed(1)
        assert abs(x.get_fader_db("/ch/01") - 0.0) < 0.3


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
