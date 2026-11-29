"""
Reproduz um culto gravado (pasta da Gravação multipista) no modo treino.

O programa funciona como se o culto estivesse acontecendo de novo:
  - os medidores da "mesa" vêm do áudio gravado de cada canal;
  - o detector de voz ouve os microfones gravados;
  - o som da live (para o LUFS e o nivelador) é uma mesa virtual: soma dos canais
    gravados com os faders e mutes atuais (os do automix e os do operador);
  - os movimentos de fader e mute que o operador fez no culto (eventos.jsonl) são
    repetidos na hora certa. O Main fica com o nivelador.

Nada é enviado à mesa de verdade (é sempre modo treino).

Uso:  python app.py --reproduzir "C:\\...\\X32 Gravacoes\\2026-12-06 1000 culto" [--inicio 12:30]
"""
import json
import logging
import os
import threading
import time

import numpy as np

log = logging.getLogger("reproducao")

BLOCK_S = 0.05


def parse_time(t):
    """'12:30' -> 750 s;  '1:02:03' -> 3723 s;  '90' -> 90 s."""
    if t in (None, ""):
        return 0.0
    parts = [float(p) for p in str(t).split(":")]
    s = 0.0
    for p in parts:
        s = s * 60 + p
    return s


class Player:
    def __init__(self, engine, folder, start_s=0.0, loop=False):
        import soundfile as sf
        from engine import parse_strips
        self.e = engine
        self.folder = folder
        with open(os.path.join(folder, "sessao.json"), encoding="utf-8") as f:
            self.session = json.load(f)
        self.fs = int(self.session["samplerate"])
        self.tracks = []          # (canal_da_placa, path, SoundFile)
        for c in self.session["canais"]:
            path = parse_strips([c["canal"]])[0]
            fn = os.path.join(folder, c["arquivo"])
            if not os.path.exists(fn):
                log.warning("faltando: %s", fn)
                continue
            self.tracks.append((int(c["placa"]), path, sf.SoundFile(fn)))
            if c.get("nome"):
                engine.x32.state[f"{path}/config/name"] = c["nome"]
        engine.capture.override_map = {c: p for c, p, _ in self.tracks}
        self.duration = max((t[2].frames for t in self.tracks), default=0) / self.fs
        self.events = self._load_events()
        self.start_s = float(start_s)
        self.loop = loop
        self.pos = self.start_s
        self.finished = False
        self._stop = threading.Event()
        self._thread = None
        self._applied = {}        # fader/on que o "operador" deixou (último aplicado)

    def _load_events(self):
        p = os.path.join(self.folder, "eventos.jsonl")
        out = []
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
        return out

    def start(self):
        cap = self.e.capture
        cap.external = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self.e.say(f"Reproduzindo gravação: {os.path.basename(self.folder)} "
                   f"({len(self.tracks)} canais, {self.duration / 60:.0f} min)")

    # ------------------------------------------------------------ operador
    def _apply_operator(self, upto, ev_i):
        """Repete os movimentos de fader/mute do operador até o instante 'upto'."""
        from engine import parse_strips
        x = self.e.x32
        while ev_i < len(self.events) and self.events[ev_i].get("t", 0) <= upto:
            row = self.events[ev_i]
            for spec, db in (row.get("fader") or {}).items():
                if spec == "main" or db is None:
                    continue
                if abs(self._applied.get(("f", spec), 999) - db) > 0.3:
                    p = parse_strips([spec])[0]
                    from x32 import db_to_fader
                    x.state[x.fader_addr(p)] = float(db_to_fader(db)) if db > -90 else 0.0
                    self._applied[("f", spec)] = db
            for spec, on in (row.get("on") or {}).items():
                if spec == "main" or on is None:
                    continue
                if self._applied.get(("o", spec)) != on:
                    p = parse_strips([spec])[0]
                    key = f"{p}/on" if p.startswith("/dca/") else f"{p}/mix/on"
                    x.state[key] = 1 if on else 0
                    self._applied[("o", spec)] = on
            ev_i += 1
        return ev_i

    # ------------------------------------------------------------ áudio
    def _gain(self, path):
        x = self.e.x32
        if x.get_on(path) is False:
            return 0.0
        db = x.get_fader_db(path)
        if db is None or db <= -89:
            return 0.0
        return 10 ** (db / 20)

    def _loop(self):
        n = int(self.fs * BLOCK_S)
        x = self.e.x32
        for _, _, sf_ in self.tracks:
            sf_.seek(min(int(self.start_s * self.fs), sf_.frames))
        ev_i = 0
        while ev_i < len(self.events) and self.events[ev_i].get("t", 0) < self.start_s:
            ev_i += 1
        if ev_i:
            ev_i = self._apply_operator(self.start_s, max(0, ev_i - 1))
        t_wall = time.time()
        while not self._stop.is_set():
            blocks, mix = {}, np.zeros(n, dtype=np.float32)
            for c, p, sf_ in self.tracks:
                y = sf_.read(n, dtype="float32", always_2d=False)
                if len(y) < n:
                    y = np.concatenate([y, np.zeros(n - len(y), dtype=np.float32)])
                blocks[c] = y
                pk = float(np.max(np.abs(y))) if len(y) else 0.0
                kind, num = p.strip("/").split("/")
                if kind in x.meters and 1 <= int(num) <= len(x.meters[kind]):
                    x.meters[kind][int(num) - 1] = pk
                mix += y * self._gain(p)
            x.meters_t = time.time()
            x.meters_count += 1
            x.meters_src = "gravação"
            main = self._gain(self.e.agc_path)
            st = np.stack([mix, mix], axis=1) * main * 0.5
            try:
                self.e.audio.meter.process(np.clip(st, -1, 1))
            except Exception as ex:
                log.debug("medidor: %s", ex)
            self.e.capture._dispatch(blocks)
            self.pos += BLOCK_S
            ev_i = self._apply_operator(self.pos, ev_i)
            if self.pos >= self.duration:
                if self.loop:
                    self.pos = 0.0
                    ev_i = 0
                    self._applied.clear()
                    for _, _, sf_ in self.tracks:
                        sf_.seek(0)
                else:
                    self.finished = True
                    self.e.say("Reprodução da gravação terminou")
                    return
            t_wall += BLOCK_S
            time.sleep(max(0.0, t_wall - time.time()))

    def stop(self):
        """Para a reprodução e fecha os arquivos (no Windows, arquivo aberto não pode ser apagado)."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        for _, _, sf_ in self.tracks:
            try:
                sf_.close()
            except Exception:
                pass

    def snapshot(self):
        return {"folder": self.folder, "pos": round(self.pos, 1), "duration": round(self.duration, 1),
                "finished": self.finished}
