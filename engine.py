"""
Automações da mesa da transmissão:
  - Nivelador automático de loudness (AGC) para manter a live em X LUFS
  - Memória de nível por cena (Louvor / Pregação / ...)
  - Mutar / desmutar grupos (Banda, Pregador, ...)
  - Ajuste fino de grupo (+/- dB)
  - Presets de masterização no Main (EQ 6 bandas + compressor)
  - Mesa completa (todos os canais: mute + fader) e editor de grupos/cenas
  - Fade out / fade in do master da live
  - Proteção da live: liga e mantém o Limitador (e um Compressor opcional) no OBS
  - Presets de canal (HPF, gate, EQ, compressor) por voz/instrumento, com Desfazer
"""
import math
import time
import threading
import logging
import collections
import json
import os
import numpy as np

from x32 import X32, fader_to_db
from loudness import LoudnessMeter
from obs_client import OBS, LIMITER_NAME, COMP_NAME

log = logging.getLogger("engine")


def parse_strips(specs):
    """'ch:1-4' -> ['/ch/01', ..., '/ch/04'];  'mg:2' -> ('mg', 2)"""
    out = []
    for s in specs:
        s = s.strip().lower()
        if s in ("main", "lr", "st"):
            out.append("/main/st"); continue
        if s == "mono":
            out.append("/main/m"); continue
        kind, rng = s.split(":")
        if "-" in rng:
            a, b = (int(v) for v in rng.split("-"))
            nums = range(a, b + 1)
        else:
            nums = [int(rng)]
        for n in nums:
            if kind == "mg":
                out.append(("mg", n))
            else:
                out.append(X32.strip_path(kind, n))
    return out


def strip_to_spec(path):
    """'/ch/01' -> 'ch:1', '/main/st' -> 'main', ('mg',2) -> 'mg:2'"""
    if isinstance(path, tuple):
        return f"mg:{path[1]}"
    if path == "/main/st":
        return "main"
    if path == "/main/m":
        return "mono"
    _, kind, n = path.split("/")
    return f"{kind}:{int(n)}"


def norm_name(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(t)).encode("ascii", "ignore").decode().lower()
    return " ".join("".join(c if c.isalnum() else " " for c in t).split())


def finite(v, default=None):
    return v if (v is not None and math.isfinite(v)) else default


class AudioInput:
    """Captura o L/R que vai para o OBS e alimenta o medidor."""

    def __init__(self, cfg, meter_factory, sim_level_fn=None):
        self.cfg = cfg
        self.fs = int(cfg.get("samplerate", 48000))
        self.meter = meter_factory(self.fs)
        self.ok = False
        self.error = ""
        self.device_name = ""
        self._sim_level_fn = sim_level_fn
        self._stream = None

    def start(self):
        if not self.cfg.get("enabled", True):
            self.error = "medição desativada no config"
            return
        if self.cfg.get("simulate"):
            if self.cfg.get("replay"):          # o som vem da gravação (reproducao.Player)
                self.ok, self.device_name = True, "gravação"
                return
            threading.Thread(target=self._sim_loop, daemon=True).start()
            self.ok = True
            return
        try:
            import sounddevice as sd
        except Exception as e:
            self.error = f"sounddevice indisponível: {e}"
            log.error(self.error)
            return
        chans = [int(c) - 1 for c in self.cfg.get("input_channels", [1, 2])]
        dev = self.cfg.get("device")
        key = lambda t: "".join(ch for ch in str(t).lower() if ch.isalnum())
        try:
            dev_index = None
            if dev:
                for i, d in enumerate(sd.query_devices()):
                    if key(dev) in key(d["name"]) and d["max_input_channels"] > max(chans):
                        dev_index = i
                        break
                if dev_index is None:
                    raise RuntimeError(f"placa '{dev}' não encontrada — escolha em Configurar → Placa de áudio")

            def cb(indata, frames, t, status):
                self.meter.process(indata[:, chans])

            self._stream = sd.InputStream(device=dev_index, channels=max(chans) + 1,
                                          samplerate=self.fs, blocksize=int(self.fs * 0.05),
                                          dtype="float32", callback=cb)
            self._stream.start()
            self.ok = True
            self.error = ""
            self.device_name = sd.query_devices(dev_index)["name"] if dev_index is not None else "padrão"
            log.info("medindo áudio em %s", sd.query_devices(dev_index)["name"] if dev_index is not None else "padrão")
        except Exception as e:
            self.error = str(e)
            log.error("áudio: %s", e)

    def restart(self):
        try:
            if self._stream:
                self._stream.stop(); self._stream.close()
        except Exception:
            pass
        self._stream = None
        self.ok = False
        self.error = ""
        self.start()

    @staticmethod
    def list_devices():
        try:
            import sounddevice as sd
            out = []
            for i, d in enumerate(sd.query_devices()):
                if d["max_input_channels"] > 0:
                    out.append({"name": d["name"], "inputs": d["max_input_channels"],
                                "api": sd.query_hostapis(d["hostapi"])["name"]})
            return out
        except Exception as e:
            return [{"name": f"(erro ao listar: {e})", "inputs": 0, "api": ""}]

    def _sim_loop(self):
        """Sinal de teste: ruído rosa com nível que depende da cena + ganho do AGC."""
        rng = np.random.default_rng(1)
        n = int(self.fs * 0.05)
        b = np.array([0.049922035, -0.095993537, 0.050612699, -0.004408786])
        a = np.array([1, -2.494956002, 2.017265875, -0.522189400])
        from scipy.signal import lfilter
        zi = np.zeros((2, 3))
        while True:
            lvl_db = self._sim_level_fn() if self._sim_level_fn else -20
            g = 10 ** (lvl_db / 20) * 4.0
            x = rng.standard_normal((n, 2))
            for c in range(2):
                x[:, c], zi[c] = lfilter(b, a, x[:, c], zi=zi[c])
            self.meter.process(np.clip(x * g, -1, 1))
            time.sleep(0.05)


class Engine:
    def __init__(self, cfg, config_path=None):
        self.cfg = cfg
        self.config_path = config_path
        self.lock = threading.RLock()
        self.x32 = X32(cfg["x32"]["ip"], dry_run=cfg["x32"].get("dry_run", False))

        o = cfg.setdefault("obs", {})
        for k, v in {"enabled": True, "host": "127.0.0.1", "port": 4455, "password": "", "source": "",
                     "protection": True, "limiter_db": -1.0, "limiter_release_ms": 60,
                     "compressor": False, "comp_threshold_db": -18.0, "comp_ratio": 3.0}.items():
            o.setdefault(k, v)
        self.obs = OBS(o["host"], o["port"], o["password"], dry_run=o.get("dry_run", False))
        self.obs.on_connect = self._obs_connected
        self.obs_inputs = []
        self.protect_status = "aguardando OBS"
        self._protect_kick = threading.Event()

        L = cfg["loudness"]
        self.target = float(L.get("target_lufs", -14))
        self.agc_enabled = bool(L.get("agc_start_enabled", True))
        self.agc_path = parse_strips([L.get("agc_strip", "main")])[0]
        self.agc_gain = 0.0                 # dB atual do fader controlado pelo AGC
        self.agc_status = "aguardando"
        self._gain_hist = collections.deque(maxlen=30)   # 3 s de histórico (100 ms)

        self._load_groups()
        self.scenes = cfg.setdefault("scenes", {})
        self.scene = None
        self.scene_gain_memory = {}          # cena -> ganho do AGC aprendido
        self.master_preset = None
        self.fading = False
        self.master_open_level = 0.0        # último nível bom do Main aberto (para "Abrir master")
        self.messages = collections.deque(maxlen=8)

        self.audio = AudioInput(cfg["audio"], lambda fs: LoudnessMeter(fs, 2), self._sim_level)

        here = os.path.dirname(os.path.abspath(__file__))
        self.lib_path = os.path.join(here, "presets_canais.json")
        self.user_presets_path = os.path.join(os.path.dirname(os.path.abspath(config_path)) if config_path else here,
                                              "presets_meus.json")
        self._load_presets()
        self.undo = {}                      # path -> lista de "fotos" anteriores
        cfg.setdefault("channel_presets", {})

        from automix import Automix
        self.automix = Automix(self)

        # áudio de vários canais pela placa USB: gravação multipista e detector de voz
        from multicanal import CardCapture
        from gravacao import Recorder
        from voz import VoiceDetector
        self.capture = CardCapture(cfg.setdefault("multicanal", {}), self.x32,
                                   simulate=bool(cfg["audio"].get("simulate")))
        self.recorder = Recorder(self, self.capture)
        self.vad = VoiceDetector(self, self.capture)
        from atualizacao import Updater
        self.updater = Updater(self)
        self.player = None
        rp = cfg.get("replay")
        if rp:
            from reproducao import Player
            self.player = Player(self, rp["pasta"], rp.get("inicio", 0.0), rp.get("repetir", False))
            self.capture.external = True

    def _load_groups(self):
        self.groups = {k: {"label": g.get("label", k), "strips": parse_strips(g.get("strips", []))}
                       for k, g in self.cfg.setdefault("groups", {}).items()}

    def save_config(self):
        if not self.config_path:
            return
        tmp = self.config_path + ".tmp"
        data = {k: v for k, v in self.cfg.items() if k != "replay"}      # reprodução não é salva
        data["audio"] = {k: v for k, v in self.cfg.get("audio", {}).items() if k != "replay"}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.config_path)

    # ------------------------------------------------------------ partida
    def start(self):
        self.x32.start()
        self.audio.start()
        self.automix.start()
        if self.player:
            self.player.start()
        elif self.x32.dry_run:
            from automix import SimMeters
            SimMeters(self).start()
        self.vad.start()
        if self.cfg["obs"].get("enabled", True):
            self.obs.start()
            threading.Thread(target=self._protect_loop, daemon=True).start()
        else:
            self.protect_status = "desativada no config"
        threading.Thread(target=self._watch_desk, daemon=True).start()
        if not self.player:
            self.updater.start()

    def _watch_desk(self):
        """Sempre que a mesa (re)conecta, lê nomes, cores, faders e mutes de tudo."""
        was = False
        while True:
            if self.x32.connected and not was:
                time.sleep(0.5)
                self.rescan()
            was = self.x32.connected
            time.sleep(1.0)

    def rescan(self):
        self.x32.scan()
        g = self.x32.get_fader_db(self.agc_path)
        self.agc_gain = g if finite(g) is not None else -90.0
        n = sum(1 for p, *_ in self.x32.all_strips() if self.x32.name_of(p))
        self.say(f"Mesa lida: {n} canais com nome")
        threading.Thread(target=self._agc_loop, daemon=True).start()

    def say(self, text):
        log.info(text)
        self.messages.appendleft({"t": time.strftime("%H:%M:%S"), "msg": text})

    # ------------------------------------------------------------ simulação
    def _sim_level(self):
        raw = {"pregacao": -24.0, "video": -18.0}.get(self.scene, -12.0)
        muted_all = all(self.group_muted(k) for k in self.groups)
        if muted_all:
            return -90.0
        return raw + self.agc_gain + 9.0

    # ------------------------------------------------------------ grupos
    def group_muted(self, key):
        g = self.groups[key]
        states = []
        for p in g["strips"]:
            if isinstance(p, tuple):
                states.append(bool(self.x32.state.get(f"/config/mute/{p[1]}", 0)))
            else:
                on = self.x32.get_on(p)
                states.append(on is False)
        return bool(states) and all(states)

    def set_group_mute(self, key, muted: bool):
        g = self.groups[key]
        for p in g["strips"]:
            if isinstance(p, tuple):
                self.x32.set_mute_group(p[1], muted)
            else:
                self.x32.set_on(p, not muted)
        self.say(f"{g['label']}: {'MUTADO' if muted else 'aberto'}")

    def trim_group(self, key, delta_db: float):
        g = self.groups[key]
        for p in g["strips"]:
            if isinstance(p, tuple):
                continue
            cur = finite(self.x32.get_fader_db(p), 0.0)
            self.x32.set_fader_db(p, max(-60.0, min(10.0, cur + delta_db)))
        self.say(f"{g['label']}: {delta_db:+.1f} dB")

    def group_level(self, key):
        vals = [finite(self.x32.get_fader_db(p)) for p in self.groups[key]["strips"] if isinstance(p, str)]
        vals = [v for v in vals if v is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    # ------------------------------------------------------------ cenas
    def apply_scene(self, sid):
        sc = self.scenes[sid]
        with self.lock:
            if self.scene:
                self.scene_gain_memory[self.scene] = self.agc_gain
            for k in sc.get("mute", []):
                if k in self.groups:
                    self.set_group_mute(k, True)
            for k in sc.get("unmute", []):
                if k in self.groups:
                    self.set_group_mute(k, False)
            if sid in self.scene_gain_memory and self.agc_enabled:
                self._set_agc_gain(self.scene_gain_memory[sid])
                self._gain_hist.clear()
            self.scene = sid
        if sc.get("mastering") in self.cfg["mastering"]["presets"]:
            self.apply_master(sc["mastering"])
        self.say(f"Cena: {sc.get('label', sid)}")

    # ------------------------------------------------------------ master
    def apply_master(self, pid):
        m = self.cfg["mastering"]
        p = m["presets"][pid]
        path = parse_strips([m.get("strip", "main")])[0]
        self.x32.set_eq(path, p["eq"])
        c = p.get("comp")
        if c:
            self.x32.set_comp(path, c["thr"], c["ratio"], c.get("attack", 10), c.get("release", 150),
                              c.get("knee", 2), c.get("makeup", 0), c.get("on", True))
        self.master_preset = pid
        self.say(f"Masterização: {p.get('label', pid)}")

    # ------------------------------------------------------------ AGC
    def _set_agc_gain(self, db):
        L = self.cfg["loudness"]
        if self.agc_gain < -40 and db > self.agc_gain:
            return      # nunca abre um Main fechado
        db = max(L.get("agc_min_db", -20), min(L.get("agc_max_db", 6), db))
        self.agc_gain = db
        self.x32.set_fader_db(self.agc_path, db)

    def _agc_loop(self):
        while True:  # nunca deixa a automação morrer por um erro inesperado
            try:
                self._agc_run()
            except Exception as e:
                log.exception("erro no nivelador: %s", e)
                self.say(f"Nivelador reiniciado após erro: {e}")
                time.sleep(1)

    def _agc_run(self):
        L = self.cfg["loudness"]
        dt = 0.1
        last_sent = None
        while True:
            time.sleep(dt)
            if not self.audio.ok:
                self.agc_status = "sem medição de áudio"
                continue
            m = self.audio.meter
            st, mo, tp = m.short_term(), m.momentary(), m.true_peak_db
            with self.lock:
                self._gain_hist.append(self.agc_gain)
                if not self.agc_enabled or self.fading:
                    self.agc_status = "desligado" if not self.agc_enabled else "fade"
                    last_sent = None
                    continue
                # se alguém mexeu no fader na mesa, respeita o novo valor
                real = finite(self.x32.get_fader_db(self.agc_path))
                if real is not None and last_sent is not None and abs(real - last_sent) > 0.6:
                    self.agc_gain = real
                    self._gain_hist.clear()
                    self.say(f"Fader do master mexido na mesa: AGC continua de {real:.1f} dB")

                # Main fechado (operador abaixou tudo): o nivelador nunca abre sozinho
                real_now = finite(self.x32.get_fader_db(self.agc_path), -90.0)
                if real_now < -40:
                    self.agc_gain = real_now
                    self.agc_status = "master fechado pelo operador"
                    last_sent = None
                    continue
                if not math.isfinite(st) or st < L.get("gate_lufs", -45) or mo < L.get("gate_lufs", -45) - 8:
                    self.agc_status = "parado (silêncio)"
                    last_sent = self.agc_gain
                    continue
                # compensa o atraso da janela de 3 s pelas mudanças de ganho recentes
                if not self._gain_hist:
                    self._gain_hist.append(self.agc_gain)
                avg_g = sum(self._gain_hist) / len(self._gain_hist)
                est = st + (self.agc_gain - avg_g)
                err = self.target - est
                step = 0.0
                if math.isfinite(tp) and tp > L.get("peak_protect_db", -0.3):
                    # quase clipando: desce um pouco. Picos normais quem segura é o Limitador do OBS.
                    step = -1.5 * dt
                    self.agc_status = "baixando (pico)"
                elif abs(err) > L.get("deadband_lu", 1.0):
                    soft = min(1.0, abs(err) / 4.0)
                    if err > 0:
                        step = min(err, L.get("max_up_db_per_s", 0.6) * dt * soft)
                        self.agc_status = "subindo"
                    else:
                        step = max(err, -L.get("max_down_db_per_s", 2.5) * dt * soft)
                        self.agc_status = "baixando"
                else:
                    self.agc_status = "no alvo"
                self.master_open_level = self.agc_gain
                if step:
                    before = self.agc_gain
                    self._set_agc_gain(self.agc_gain + step)
                    if self.agc_gain == before:
                        self.agc_status = "no limite do fader"
                last_sent = self.agc_gain

    # ------------------------------------------------------------ presets de canal
    def _load_presets(self):
        with open(self.lib_path, encoding="utf-8") as f:
            self.library = json.load(f)
        self.user_presets = {"presets": []}
        if os.path.exists(self.user_presets_path):
            try:
                with open(self.user_presets_path, encoding="utf-8") as f:
                    self.user_presets = json.load(f)
            except Exception as e:
                log.warning("presets_meus.json inválido: %s", e)
        self.preset_index = {p["id"]: p for c in self.library["categorias"] for p in c["presets"]}
        for p in self.user_presets["presets"]:
            self.preset_index[p["id"]] = p

    def presets_payload(self):
        return {"categorias": self.library["categorias"],
                "meus": self.user_presets["presets"],
                "aplicados": self.cfg.get("channel_presets", {})}

    @staticmethod
    def _preset_target_ok(path):
        return path.startswith("/ch/") or path.startswith("/auxin/")

    def apply_channel_preset(self, path, pid, remember_undo=True):
        if not self._preset_target_ok(path):
            raise ValueError("presets de canal só valem para Canais (1-32) e Aux In")
        p = self.preset_index.get(pid)
        if p is None:
            raise ValueError(f"preset desconhecido: {pid}")
        if remember_undo:
            snap = self.x32.proc_snapshot(path)
            if snap:
                self.undo.setdefault(path, []).append(snap)
                self.undo[path] = self.undo[path][-5:]
        if "raw" in p:                                   # preset salvo pelo usuário
            keys = set(self.x32.proc_keys(path))
            self.x32.proc_restore(path, {k: v for k, v in p["raw"].items() if k in keys})
        else:
            bands = [{"type": b[0], "freq": b[1], "gain": b[2], "q": b[3]} for b in p["eq"]]
            self.x32.set_eq(path, bands)
            if path.startswith("/ch/"):
                self.x32.set_hpf(path, p.get("hpf"))
                self.x32.set_gate(path, p.get("gate"))
                c = p.get("comp")
                if c:
                    self.x32.set_comp(path, c["thr"], c["ratio"], c.get("attack", 10), c.get("release", 150),
                                      c.get("knee", 2), c.get("makeup", 0), True)
                else:
                    self.x32.send(f"{path}/dyn/on", 0)
        self.cfg.setdefault("channel_presets", {})[strip_to_spec(path)] = pid
        name = self.x32.name_of(path) or strip_to_spec(path)
        self.say(f"Preset “{p['label']}” em {name}")

    def undo_channel(self, path):
        stack = self.undo.get(path)
        if not stack:
            raise ValueError("nada para desfazer neste canal")
        self.x32.proc_restore(path, stack.pop())
        self.cfg.get("channel_presets", {}).pop(strip_to_spec(path), None)
        self.save_config()
        self.say(f"Desfeito: {self.x32.name_of(path) or strip_to_spec(path)} voltou como estava")

    def save_user_preset(self, path, label):
        label = (label or "").strip()
        if not label:
            raise ValueError("dê um nome ao preset")
        snap = self.x32.proc_snapshot(path, wait=1.0)
        if not snap:
            raise ValueError("a mesa não respondeu; confira a conexão")
        used = set(self.preset_index)
        pid = "meu_" + self._slug(label, {u[4:] for u in used if u.startswith("meu_")})
        self.user_presets["presets"].append({"id": pid, "label": label, "raw": snap,
                                             "origem": self.x32.name_of(path) or strip_to_spec(path)})
        with open(self.user_presets_path, "w", encoding="utf-8") as f:
            json.dump(self.user_presets, f, ensure_ascii=False, indent=2)
        self._load_presets()
        self.say(f"Meu preset salvo: “{label}”")
        return pid

    def delete_user_preset(self, pid):
        self.user_presets["presets"] = [p for p in self.user_presets["presets"] if p["id"] != pid]
        with open(self.user_presets_path, "w", encoding="utf-8") as f:
            json.dump(self.user_presets, f, ensure_ascii=False, indent=2)
        self._load_presets()

    def suggest_presets(self):
        """Sugere um preset para cada canal com nome, pela palavra mais específica que bater."""
        kw = []
        for c in self.library["categorias"]:
            for p in c["presets"]:
                for m in p.get("match", []):
                    kw.append((norm_name(m), p["id"]))
        out = []
        for path, kind, n, default in self.x32.all_strips():
            if kind not in ("ch", "auxin"):
                continue
            name = self.x32.name_of(path)
            if not name:
                continue
            nn = norm_name(name)
            tokens = set(nn.split())
            best = None
            for k, pid in kw:
                hit = (k in tokens) if len(k) <= 3 else (k in nn)
                if hit and (best is None or len(k) > len(best[0])):
                    best = (k, pid)
            out.append({"path": path, "spec": strip_to_spec(path), "name": name, "default": default,
                        "preset": best[1] if best else "",
                        "current": self.cfg.get("channel_presets", {}).get(strip_to_spec(path), "")})
        return out

    # ------------------------------------------------------------ proteção (OBS)
    def _obs_connected(self):
        try:
            self.obs_inputs = self.obs.audio_inputs()
        except Exception as e:
            log.warning("OBS: não li as fontes: %s", e)
        o = self.cfg["obs"]
        if not o.get("source") and self.obs_inputs:
            # tenta adivinhar a fonte da mesa pelo nome
            guess = [n for n in self.obs_inputs if any(w in n.lower() for w in ("x32", "x-usb", "xusb", "mesa", "behringer"))]
            if len(guess) == 1:
                o["source"] = guess[0]
                self.save_config()
                self.say(f"OBS: usando a fonte “{guess[0]}” para a proteção")
        self._protect_kick.set()

    def _protect_loop(self):
        """Confere a cada 5 s se o limitador continua lá e ligado (ou se o OBS reiniciou)."""
        announced = None
        while True:
            self._protect_kick.wait(5.0)
            self._protect_kick.clear()
            o = self.cfg["obs"]
            src = o.get("source")
            if not self.obs.connected:
                self.protect_status = "OBS desconectado" + (f" ({self.obs.last_error})" if self.obs.last_error else "")
                announced = None
                continue
            if not src:
                self.protect_status = "escolha a fonte de áudio em Configurar"
                continue
            try:
                if o.get("protection", True):
                    comp_on = bool(o.get("compressor"))
                    comp_changed = False
                    if comp_on or self.obs.get_filter(src, COMP_NAME) is not None:
                        comp_changed = self.obs.ensure_filter(src, COMP_NAME, "compressor_filter", {
                            "ratio": float(o.get("comp_ratio", 3.0)),
                            "threshold": float(o.get("comp_threshold_db", -18.0)),
                            "attack_time": 6, "release_time": 60, "output_gain": 0.0}, enabled=comp_on)
                    changed = self.obs.ensure_filter(src, LIMITER_NAME, "limiter_filter", {
                        "threshold": float(o.get("limiter_db", -1.0)),
                        "release": int(o.get("limiter_release_ms", 60))})
                    changed = changed or comp_changed
                    self.obs.move_filter_last(src, LIMITER_NAME)
                    self.protect_status = "ativa"
                    if changed or announced != "on":
                        self.say(f"Proteção ligada no OBS: limitador em {o.get('limiter_db', -1.0):.1f} dB"
                                 + (" + compressor" if comp_on else "") + f" (“{src}”)")
                    announced = "on"
                else:
                    self.obs.disable_filter(src, LIMITER_NAME)
                    self.obs.disable_filter(src, COMP_NAME)
                    self.protect_status = "desligada"
                    if announced != "off":
                        self.say("Proteção do OBS DESLIGADA")
                    announced = "off"
            except Exception as e:
                self.protect_status = f"erro: {e}"
                if announced != "err":
                    self.say(f"OBS: não consegui ajustar a proteção ({e})")
                announced = "err"

    # ------------------------------------------------------------ fade
    def fade_out(self):
        """Fechar master: desce suave até −∞."""
        secs = float(self.cfg.get("fade_seconds", 6))
        with self.lock:
            cur = finite(self.x32.get_fader_db(self.agc_path), -90.0)
            if cur < -40:
                self.say("O master já está fechado")
                return
            self.fading = True
            self.master_open_level = cur
        steps = max(1, int(secs * 20))
        for i in range(1, steps + 1):
            self.x32.set_fader_db(self.agc_path, cur - (cur + 60) * (i / steps))
            time.sleep(secs / steps)
        self.x32.set_fader_db(self.agc_path, -90)
        with self.lock:
            self.agc_gain = -90.0
            self.fading = False
        self.say("Master FECHADO")

    def fade_in(self):
        """Abrir master: sobe suave até o último nível bom (ou 0 dB na primeira vez)."""
        L = self.cfg["loudness"]
        with self.lock:
            target = self.scene_gain_memory.get(self.scene, self.master_open_level) if self.scene else self.master_open_level
            target = max(L.get("agc_min_db", -20), min(L.get("agc_max_db", 6), target if target > -40 else 0.0))
            start = finite(self.x32.get_fader_db(self.agc_path), -90.0)
            if start >= target - 0.5:
                self.say("O master já está aberto")
                return
            self.fading = True
        secs = float(self.cfg.get("fade_seconds", 6)) / 2
        steps = max(1, int(secs * 20))
        s0 = max(start, -60.0)
        for i in range(1, steps + 1):
            self.x32.set_fader_db(self.agc_path, s0 + (target - s0) * (i / steps))
            time.sleep(secs / steps)
        with self.lock:
            self.agc_gain = target
            self._gain_hist.clear()
            self.fading = False
        self.say(f"Master ABERTO em {target:+.1f} dB")

    # ------------------------------------------------------------ estado p/ tela
    def snapshot(self):
        m = self.audio.meter
        r = lambda v: round(v, 1) if v is not None and math.isfinite(v) else None
        return {
            "x32": {"connected": self.x32.connected, "ip": self.x32.ip, "dry_run": self.x32.dry_run,
                    "info": self.x32.desk_info},
            "audio": {"ok": self.audio.ok, "error": self.audio.error, "device": self.audio.device_name},
            "obs": {"enabled": self.cfg["obs"].get("enabled", True), "connected": self.obs.connected,
                    "dry_run": self.obs.dry_run, "host": self.cfg["obs"]["host"],
                    "port": self.cfg["obs"]["port"], "source": self.cfg["obs"].get("source", ""),
                    "inputs": self.obs_inputs, "protection": self.cfg["obs"].get("protection", True),
                    "compressor": bool(self.cfg["obs"].get("compressor")),
                    "limiter_db": self.cfg["obs"].get("limiter_db", -1.0),
                    "status": self.protect_status},
            "loud": {"momentary": r(m.momentary()), "short": r(m.short_term()),
                     "integrated": r(m.integrated()), "tp": r(m.true_peak_db),
                     "tp_hold": r(m.peak_hold()), "target": self.target},
            "agc": {"enabled": self.agc_enabled, "gain": r(self.agc_gain), "status": self.agc_status,
                    "master_open": finite(self.x32.get_fader_db(self.agc_path), -90.0) > -40,
                    "min": self.cfg["loudness"].get("agc_min_db", -20),
                    "max": self.cfg["loudness"].get("agc_max_db", 6)},
            "groups": [{"id": k, "label": g["label"], "muted": self.group_muted(k),
                        "level": self.group_level(k),
                        "strips": [strip_to_spec(p) for p in g["strips"]]} for k, g in self.groups.items()],
            "scenes": [{"id": k, "label": s.get("label", k), "mute": s.get("mute", []),
                        "unmute": s.get("unmute", []), "mastering": s.get("mastering", "")}
                       for k, s in self.scenes.items()],
            "scene": self.scene,
            "presets": [{"id": k, "label": p.get("label", k)}
                        for k, p in self.cfg["mastering"]["presets"].items()],
            "preset": self.master_preset,
            "fading": self.fading,
            "messages": list(self.messages),
            "automix": self.automix.snapshot(),
            "rec": self.recorder.snapshot(),
            "voz": self.vad.snapshot(),
            "replay": self.player.snapshot() if self.player else None,
            "update": self.updater.snapshot(),
        }

    # ------------------------------------------------------------ ações vindas da tela
    def action(self, a: dict):
        kind = a.get("action")
        if kind not in ("obs_refresh", "audio_devices", "discover", "ch_suggest", "rec_devices", "update_check"):
            self.recorder.log_action(a)
        if kind == "group_mute": self.set_group_mute(a["group"], bool(a["muted"]))
        elif kind == "group_trim": self.trim_group(a["group"], float(a["db"]))
        elif kind == "scene": self.apply_scene(a["id"])
        elif kind == "master": self.apply_master(a["id"])
        elif kind == "agc":
            with self.lock:
                self.agc_enabled = bool(a["enabled"])
                self._gain_hist.clear()
            self.say(f"Nivelador automático {'LIGADO' if self.agc_enabled else 'DESLIGADO'}")
        elif kind == "target":
            self.target = max(-30.0, min(-8.0, float(a["lufs"])))
            self.say(f"Alvo de loudness: {self.target:.0f} LUFS")
        elif kind == "master_gain":
            with self.lock:
                cur = finite(self.x32.get_fader_db(self.agc_path), -90.0)
                if cur < -40:
                    raise ValueError("o master está fechado — use o botão “Abrir master”")
                self.agc_gain = cur
                self._set_agc_gain(self.agc_gain + float(a["db"]))
                self._gain_hist.clear()
        elif kind == "fade_out": threading.Thread(target=self.fade_out, daemon=True).start()
        elif kind == "fade_in": threading.Thread(target=self.fade_in, daemon=True).start()
        elif kind == "reset_integrated": self.audio.meter.reset_integrated(); self.say("LUFS integrado zerado")
        elif kind == "mute_all":
            for k in self.groups: self.set_group_mute(k, True)
        # ---- mesa completa
        elif kind == "strip_on":
            self.x32.set_on(a["path"], bool(a["on"]))
        elif kind == "strip_fader":
            v = max(0.0, min(1.0, float(a["value"])))
            self.x32.send(self.x32.fader_addr(a["path"]), v)
            if a["path"] == self.agc_path:
                with self.lock:
                    self.agc_gain = fader_to_db(v) if v > 0 else -90.0
                    self._gain_hist.clear()
        elif kind == "rescan":
            threading.Thread(target=self.rescan, daemon=True).start()
        # ---- proteção OBS
        elif kind == "protection":
            self.cfg["obs"]["protection"] = bool(a["enabled"]); self.save_config(); self._protect_kick.set()
        elif kind == "obs_compressor":
            self.cfg["obs"]["compressor"] = bool(a["enabled"]); self.save_config(); self._protect_kick.set()
            self.say(f"Compressor do OBS {'ligado' if a['enabled'] else 'desligado'}")
        elif kind == "obs_save":
            o = self.cfg["obs"]
            o["host"] = a.get("host", o["host"]).strip() or "127.0.0.1"
            o["port"] = int(a.get("port", o["port"]))
            if a.get("password") is not None:
                o["password"] = a["password"]
            if a.get("source") is not None:
                o["source"] = a["source"]
            self.save_config()
            self.obs.reconfigure(o["host"], o["port"], o["password"])
            self._protect_kick.set()
            self.say("Configuração do OBS salva")
        elif kind == "obs_refresh":
            if self.obs.connected:
                self.obs_inputs = self.obs.audio_inputs()
            return {"inputs": self.obs_inputs}
        # ---- automix
        elif kind == "automix":
            self.automix.cfg["enabled"] = bool(a["enabled"]); self.save_config()
        elif kind == "automix_learn":
            self.automix.learn()
        elif kind == "automix_save":
            self.automix.save_config(a["config"])
        # ---- presets de canal
        elif kind == "ch_preset":
            self.apply_channel_preset(a["path"], a["preset"]); self.save_config()
        elif kind == "ch_preset_many":
            for it in a["items"]:
                self.apply_channel_preset(it["path"], it["preset"])
            self.save_config()
            self.say(f"Presets aplicados em {len(a['items'])} canais")
        elif kind == "ch_undo":
            self.undo_channel(a["path"])
        elif kind == "ch_preset_save":
            return {"id": self.save_user_preset(a["path"], a["label"])}
        elif kind == "ch_preset_delete":
            self.delete_user_preset(a["id"])
        elif kind == "ch_suggest":
            return {"items": self.suggest_presets()}
        # ---- placa de áudio
        elif kind == "audio_devices":
            return {"devices": AudioInput.list_devices(), "current": self.cfg["audio"].get("device", ""),
                    "channels": self.cfg["audio"].get("input_channels", [1, 2])}
        elif kind == "set_audio":
            self.cfg["audio"]["device"] = a["device"]
            if a.get("channels"):
                self.cfg["audio"]["input_channels"] = [int(c) for c in a["channels"]][:2]
            self.save_config()
            self.audio.cfg = self.cfg["audio"]
            self.audio.restart()
            self.say(f"Placa de áudio: {self.audio.device_name or a['device']}" + ("" if self.audio.ok else f" — {self.audio.error}"))
        # ---- configuração
        elif kind == "discover":
            return {"found": X32.discover()}
        elif kind == "set_ip":
            self.x32.ip = a["ip"].strip()
            self.x32.connected = False
            self.cfg["x32"]["ip"] = self.x32.ip
            self.save_config()
            self.say(f"Mesa: IP {self.x32.ip}")
        elif kind == "save_groups":
            self._save_groups(a["groups"])
        elif kind == "save_scenes":
            self._save_scenes(a["scenes"])
        # ---- gravação multipista e detector de voz
        elif kind == "rec_start":
            self.recorder.start(a.get("label") or "culto")
        elif kind == "rec_stop":
            threading.Thread(target=self.recorder.stop, daemon=True).start()
        elif kind == "rec_config":
            from multicanal import build_map
            mc = self.cfg["multicanal"]
            if a.get("mapa") is not None:
                build_map(a["mapa"])                      # valida antes de salvar
                mc["mapa"] = a["mapa"]
            if a.get("device") is not None:
                mc["device"] = a["device"].strip()
            g = self.cfg["gravacao"]
            if a.get("pasta") is not None:
                g["pasta"] = a["pasta"].strip()
            if a.get("min_livre_gb") is not None:
                g["min_livre_gb"] = max(1, float(a["min_livre_gb"]))
            self.save_config()
            if self.vad.enabled:
                self.vad.enable(True, save=False)
            self.say("Gravação multipista: configuração salva")
        elif kind == "rec_devices":
            from multicanal import plan_streams, build_map
            try:
                import sounddevice as sd
                devs = [dict(d, index=i) for i, d in enumerate(sd.query_devices())]
            except Exception as ex:
                return {"devices": [], "error": str(ex)}
            mc = self.cfg["multicanal"]
            plan, missing = plan_streams(devs, mc.get("device", "X_UF"), list(build_map(mc.get("mapa"))))
            return {"devices": AudioInput.list_devices(),
                    "plan": [{"name": n, "card": sorted(c)} for _, n, c in plan], "missing": missing}
        # ---- atualização
        elif kind == "update_check":
            self.updater.check()
            if self.updater.error:
                raise ValueError(self.updater.error)
            if not self.updater.available():
                self.say(f"Você já tem a versão mais nova ({self.updater.snapshot()['current']})")
        elif kind == "update_install":
            self.updater.install()
        elif kind == "voz":
            self.vad.enable(bool(a["enabled"]))
            self.say(f"Detector de voz (IA) {'LIGADO' if self.vad.enabled else 'DESLIGADO'}"
                     + (f" — {self.vad.error}" if self.vad.error else ""))
        elif kind == "voz_config":
            v = self.vad.cfg
            if a.get("canais") is not None:
                v["canais"] = [c.strip() for c in a["canais"] if c.strip()]
            if a.get("limiar") is not None:
                v["limiar"] = max(0.1, min(0.95, float(a["limiar"])))
            self.save_config()
            if self.vad.enabled:
                self.vad.enable(True, save=False)
        else:
            raise ValueError(f"ação desconhecida: {kind}")

    @staticmethod
    def _slug(label, used):
        import re
        import unicodedata
        base = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
        base = re.sub(r"[^a-z0-9]+", "_", base).strip("_") or "grupo"
        k, i = base, 2
        while k in used:
            k, i = f"{base}_{i}", i + 1
        return k

    def _save_groups(self, groups):
        """groups: [{id?, label, strips:['ch:1','dca:2',...]}] na ordem da tela."""
        new, used = {}, set()
        for g in groups:
            label = (g.get("label") or "").strip()
            if not label:
                continue
            gid = g.get("id") or self._slug(label, used | set(new))
            parse_strips(g.get("strips", []))      # valida
            new[gid] = {"label": label, "strips": list(g.get("strips", []))}
            used.add(gid)
        with self.lock:
            self.cfg["groups"] = new
            self._load_groups()
            for sc in self.scenes.values():          # tira das cenas grupos apagados
                sc["mute"] = [k for k in sc.get("mute", []) if k in new]
                sc["unmute"] = [k for k in sc.get("unmute", []) if k in new]
        self.save_config()
        self.say(f"Grupos salvos ({len(new)})")

    def _save_scenes(self, scenes):
        """scenes: [{id?, label, mute:[...], unmute:[...], mastering}]"""
        new, used = {}, set()
        for s in scenes:
            label = (s.get("label") or "").strip()
            if not label:
                continue
            sid = s.get("id") or self._slug(label, used | set(new))
            new[sid] = {"label": label,
                        "mute": [k for k in s.get("mute", []) if k in self.groups],
                        "unmute": [k for k in s.get("unmute", []) if k in self.groups],
                        "mastering": s.get("mastering", "")}
            used.add(sid)
        with self.lock:
            self.cfg["scenes"] = new
            self.scenes = new
            if self.scene not in new:
                self.scene = None
        self.save_config()
        self.say(f"Cenas salvas ({len(new)})")

    # ------------------------------------------------------------ mesa completa
    def mixer_snapshot(self):
        out = []
        for path, kind, n, default in self.x32.all_strips():
            f = self.x32.state.get(self.x32.fader_addr(path))
            on = self.x32.get_on(path)
            name = self.x32.name_of(path)
            out.append({"path": path, "spec": strip_to_spec(path), "kind": kind, "n": n,
                        "default": default, "name": name or "",
                        "color": self.x32.color_of(path),
                        "fader": f, "db": (round(fader_to_db(f), 1) if f else None),
                        "on": on, "preset": self.cfg.get("channel_presets", {}).get(strip_to_spec(path), ""),
                        "meter": (round(self.x32.meter_db(path), 1) if self.x32.meter_db(path) is not None else None),
                        "auto": round(self.automix.ch_offset.get(path, 0.0), 1) if self.automix.cfg.get("enabled") else 0})
        return {"strips": out, "connected": self.x32.connected}
