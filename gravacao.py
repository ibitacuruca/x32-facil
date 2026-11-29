"""
Gravação multipista do culto + registro do que o operador e as automações fizeram.

Cada gravação vira uma pasta (ex.: "2026-12-06 1000 culto"):
  01 Kick.flac, 02 Snare.flac, ...   um arquivo por canal da mesa (FLAC 24 bits, sem perda)
  sessao.json                        mapa placa -> canal, nomes, taxa, versão, início
  eventos.jsonl                      10x por segundo: faders, mutes, Main, cena, LUFS,
                                     nivelador e automix (o "o que o operador fez")
  acoes.jsonl                        cada botão tocado no painel (sem senhas)

Esses arquivos servem para (1) ouvir e remixar o culto, (2) testar o automix e a
IA fora do culto ("reproduzir gravação" no modo treino) e (3) treinar modelos que
aprendem com as decisões de quem mixa na igreja.
"""
import datetime
import json
import logging
import os
import queue
import re
import shutil
import threading
import time

log = logging.getLogger("gravacao")

DEFAULTS = {
    "pasta": "",                 # vazio = Música\X32 Gravacoes
    "min_livre_gb": 20,          # para sozinho se o disco ficar com menos que isso
    "max_horas": 4,              # trava de segurança
    "formato": "FLAC",
    "subtipo": "PCM_24",
    "eventos_hz": 10,
}


def default_folder():
    home = os.path.expanduser("~")
    for name in ("Music", "Músicas", "Musicas"):
        if os.path.isdir(os.path.join(home, name)):
            return os.path.join(home, name, "X32 Gravacoes")
    return os.path.join(home, "X32 Gravacoes")


def safe_name(t):
    t = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(t)).strip().strip(".")
    return t or "canal"


def _clean_action(a):
    """Tira senhas e qualquer coisa parecida antes de gravar no disco."""
    if isinstance(a, dict):
        return {k: ("***" if "pass" in k.lower() or "senha" in k.lower() else _clean_action(v))
                for k, v in a.items()}
    if isinstance(a, list):
        return [_clean_action(v) for v in a]
    return a


class Recorder:
    def __init__(self, engine, capture):
        self.e = engine
        self.cap = capture
        cfg = engine.cfg.setdefault("gravacao", {})
        for k, v in DEFAULTS.items():
            cfg.setdefault(k, v)
        self.cfg = cfg
        self.lock = threading.RLock()
        self.recording = False
        self.folder = ""
        self.t_start = 0.0
        self.error = ""
        self.stop_reason = ""
        self.files = {}          # canal da placa -> SoundFile
        self.frames = {}         # canal da placa -> amostras gravadas
        self.paths = {}          # canal da placa -> path da mesa
        self._q = None
        self._writer = None
        self._events = None
        self._actions = None
        self._dropped = 0

    # ---------------------------------------------------------------- utilidades
    def base_folder(self):
        return self.cfg.get("pasta") or default_folder()

    def free_gb(self, path=None):
        p = path or self.base_folder()
        while p and not os.path.exists(p):
            p = os.path.dirname(p)
        try:
            return shutil.disk_usage(p or os.path.expanduser("~")).free / 1e9
        except OSError:
            return None

    def bytes_written(self):
        tot = 0
        for c in list(self.files):
            try:
                tot += os.path.getsize(self.files[c].name)
            except (OSError, AttributeError):
                pass
        return tot

    # ---------------------------------------------------------------- iniciar / parar
    def start(self, label="culto"):
        import soundfile as sf
        with self.lock:
            if self.recording:
                return
            self.error = ""
            self.stop_reason = ""
            cmap = self.cap.card_map()
            if not cmap:
                raise ValueError("nenhum canal no mapa da placa (Configurar → Gravação multipista)")
            free = self.free_gb()
            if free is not None and free < float(self.cfg["min_livre_gb"]):
                raise ValueError(f"pouco espaço em disco: {free:.0f} GB livres "
                                 f"(mínimo {self.cfg['min_livre_gb']} GB)")
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M")
            folder = os.path.join(self.base_folder(), f"{stamp} {safe_name(label)}")
            os.makedirs(folder, exist_ok=True)
            fs = self.cap.fs
            files, used = {}, set()
            for c, p in sorted(cmap.items()):
                from engine import strip_to_spec
                kind, n = strip_to_spec(p).split(":")
                nome = self.e.x32.name_of(p) or ""
                base = f"{int(n):02d} {nome}" if kind == "ch" else f"{kind}{int(n)} {nome}"
                fn = safe_name(base.strip())
                while fn in used:
                    fn += "_"
                used.add(fn)
                files[c] = sf.SoundFile(os.path.join(folder, fn + "." + self.cfg["formato"].lower()), "w",
                                        samplerate=fs, channels=1,
                                        format=self.cfg["formato"], subtype=self.cfg["subtipo"])
            self.files, self.paths = files, dict(cmap)
            self.frames = {c: 0 for c in files}
            self.folder = folder
            self.t_start = time.time()
            self._dropped = 0
            self._write_session(folder, cmap, fs, label)
            self._events = open(os.path.join(folder, "eventos.jsonl"), "w", encoding="utf-8")
            self._actions = open(os.path.join(folder, "acoes.jsonl"), "w", encoding="utf-8")
            self._q = queue.Queue(maxsize=2000)
            self.recording = True
            self._writer = threading.Thread(target=self._write_loop, daemon=True)
            self._writer.start()
            threading.Thread(target=self._events_loop, daemon=True).start()
            self.cap.subscribe("gravacao", self._on_audio, list(files))
        self.e.say(f"Gravação multipista INICIADA ({len(files)} canais)")
        log.info("gravando em %s", folder)

    def stop(self, reason="parado pelo operador"):
        with self.lock:
            if not self.recording:
                return
            self.recording = False
            self.stop_reason = reason
            self.cap.unsubscribe("gravacao")
        if self._writer:
            self._q.put(None)
            self._writer.join(timeout=10)
        with self.lock:
            for f in self.files.values():
                try:
                    f.close()
                except Exception:
                    pass
            for fh in (self._events, self._actions):
                try:
                    fh and fh.close()
                except Exception:
                    pass
            self._events = self._actions = None
            self._finish_session()
            self.files = {}
        dur = time.time() - self.t_start
        self.e.say(f"Gravação multipista PARADA ({dur / 60:.0f} min) — {reason}")

    # ---------------------------------------------------------------- áudio
    def _on_audio(self, blocks):
        if not self.recording:
            return
        try:
            self._q.put_nowait((time.time(), blocks))
        except queue.Full:
            self._dropped += 1

    def _write_loop(self):
        last_check = 0.0
        while True:
            item = self._q.get()
            if item is None:
                break
            _, blocks = item
            for c, x in blocks.items():
                f = self.files.get(c)
                if f is not None:
                    try:
                        f.write(x)
                        self.frames[c] += len(x)
                    except Exception as e:
                        self.error = f"erro ao gravar: {e}"
            now = time.time()
            if now - last_check > 5:
                last_check = now
                free = self.free_gb(self.folder)
                if free is not None and free < float(self.cfg["min_livre_gb"]) / 2:
                    threading.Thread(target=self.stop, args=(f"disco quase cheio ({free:.0f} GB livres)",),
                                     daemon=True).start()
                elif now - self.t_start > float(self.cfg["max_horas"]) * 3600:
                    threading.Thread(target=self.stop, args=("tempo máximo atingido",), daemon=True).start()

    # ---------------------------------------------------------------- registro
    def _write_session(self, folder, cmap, fs, label):
        from engine import strip_to_spec
        from versao import __version__ as ver
        data = {
            "programa": "X32 Fácil", "versao": ver, "rotulo": label,
            "inicio": datetime.datetime.now().isoformat(timespec="seconds"),
            "inicio_unix": self.t_start, "samplerate": fs,
            "formato": self.cfg["formato"], "subtipo": self.cfg["subtipo"],
            "dispositivos": self.cap.devices_used,
            "canais": [{"placa": c, "canal": strip_to_spec(p), "nome": self.e.x32.name_of(p) or "",
                        "arquivo": os.path.basename(self.files[c].name)} for c, p in sorted(cmap.items())],
            "grupos": {k: {"label": g["label"], "canais": [strip_to_spec(p) for p in g["strips"]]}
                       for k, g in self.e.groups.items()},
            "alvo_lufs": self.e.target,
            "mesa": self.e.x32.desk_info,
        }
        with open(os.path.join(folder, "sessao.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _finish_session(self):
        p = os.path.join(self.folder, "sessao.json")
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            data["fim"] = datetime.datetime.now().isoformat(timespec="seconds")
            data["duracao_s"] = round(time.time() - self.t_start, 1)
            data["amostras"] = {str(c): n for c, n in self.frames.items()}
            data["blocos_perdidos"] = self._dropped
            data["motivo_fim"] = self.stop_reason
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            log.warning("sessao.json: %s", e)

    def _event_row(self):
        e, x = self.e, self.e.x32
        r = lambda v: None if v is None else round(v, 2)
        strips = set(self.paths.values()) | {e.agc_path}
        for g in e.groups.values():
            strips.update(p for p in g["strips"] if isinstance(p, str))
        from engine import strip_to_spec
        m = e.audio.meter
        row = {
            "t": round(time.time() - self.t_start, 2),
            "cena": e.scene, "master_preset": e.master_preset,
            "lufs_m": r(m.momentary()), "lufs_s": r(m.short_term()),
            "nivelador": {"ligado": e.agc_enabled, "ganho": r(e.agc_gain), "estado": e.agc_status},
            "fader": {}, "on": {}, "medidor": {},
            "automix": {strip_to_spec(p): round(v, 2) for p, v in e.automix.ch_offset.items()},
        }
        for p in strips:
            k = strip_to_spec(p)
            fd = x.get_fader_db(p)
            row["fader"][k] = r(fd if fd is None or fd > -90 else -90.0)
            row["on"][k] = x.get_on(p)
            md = x.meter_db(p)
            if md is not None:
                row["medidor"][k] = r(md)
        vad = getattr(e, "vad", None)
        if vad is not None and vad.enabled:
            row["voz"] = {strip_to_spec(p): round(v, 2) for p, v in vad.probs().items()}
        return row

    def _events_loop(self):
        period = 1.0 / float(self.cfg.get("eventos_hz", 10))
        while self.recording:
            t0 = time.time()
            try:
                row = self._event_row()
                with self.lock:
                    if self._events:
                        self._events.write(json.dumps(row, ensure_ascii=False) + "\n")
            except Exception as ex:
                log.debug("eventos: %s", ex)
            time.sleep(max(0.0, period - (time.time() - t0)))

    def log_action(self, a):
        if not self.recording:
            return
        with self.lock:
            if self._actions:
                row = {"t": round(time.time() - self.t_start, 2), "acao": _clean_action(a)}
                self._actions.write(json.dumps(row, ensure_ascii=False) + "\n")
                self._actions.flush()

    # ---------------------------------------------------------------- tela
    def snapshot(self):
        free = self.free_gb(self.folder if self.recording else None)
        out = {"recording": self.recording, "folder": self.folder, "base": self.base_folder(),
               "error": self.error, "stop_reason": self.stop_reason,
               "free_gb": None if free is None else round(free, 1),
               "min_free_gb": self.cfg["min_livre_gb"],
               "capture": self.cap.snapshot()}
        if self.recording:
            out["seconds"] = round(time.time() - self.t_start)
            out["mb"] = round(self.bytes_written() / 1e6)
            out["tracks"] = len(self.files)
            out["dropped"] = self._dropped
        return out
