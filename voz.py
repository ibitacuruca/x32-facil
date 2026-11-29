"""
Detector de voz com IA (Silero VAD) nos microfones de fala e nos vocais.

O automix hoje decide se um microfone "está falando" pelo nível do medidor
comparado com o vazamento. Isso confunde quando a banda vaza alto num mic
de voz. Com o áudio de cada canal vindo pela placa USB, uma rede neural
pequena (Silero VAD, licença MIT, ~2 MB, roda no processador) diz com
muito mais certeza quem está falando ou cantando de verdade.

Quando o detector tem dados recentes de um canal, o automix usa a resposta
dele (ducking e divisão de ganho). Sem dados (placa desligada, canal fora do
mapa), o automix volta sozinho ao método antigo, pelo medidor.
"""
import collections
import logging
import os
import queue
import sys
import threading
import time

import numpy as np

log = logging.getLogger("voz")

DEFAULTS = {
    "enabled": False,
    "canais": [],          # vazio = canais dos grupos de voz + divisão de ganho do automix
    "limiar": 0.5,         # probabilidade de voz para contar como "falando"
    "segurar_s": 0.35,     # continua "falando" por este tempo depois da última frase
}

SR = 16000
CHUNK = 512                # 32 ms a 16 kHz (o que o modelo pede)
CONTEXT = 64


def model_path():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "modelos", "silero_vad.onnx")


class SileroVAD:
    """Silero VAD v5 em ONNX, um estado por canal (sem precisar de torch)."""

    def __init__(self, path=None):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self.sess = ort.InferenceSession(path or model_path(), sess_options=opts,
                                         providers=["CPUExecutionProvider"])
        self.state = {}
        self.ctx = {}

    def reset(self, key=None):
        if key is None:
            self.state.clear(); self.ctx.clear()
        else:
            self.state.pop(key, None); self.ctx.pop(key, None)

    def __call__(self, key, chunk):
        """chunk: 512 amostras float32 a 16 kHz -> probabilidade de voz (0..1)."""
        st = self.state.get(key)
        if st is None:
            st = np.zeros((2, 1, 128), dtype=np.float32)
        ctx = self.ctx.get(key)
        if ctx is None:
            ctx = np.zeros(CONTEXT, dtype=np.float32)
        x = np.concatenate([ctx, chunk.astype(np.float32)])[None, :]
        out, st = self.sess.run(None, {"input": x, "state": st, "sr": np.array(SR, dtype=np.int64)})
        self.state[key] = st
        self.ctx[key] = x[0, -CONTEXT:]
        return float(out[0, 0])


class VoiceDetector:
    def __init__(self, engine, capture):
        self.e = engine
        self.cap = capture
        cfg = engine.cfg.setdefault("voz", {})
        for k, v in DEFAULTS.items():
            cfg.setdefault(k, v if not isinstance(v, list) else list(v))
        self.cfg = cfg
        self.model = None
        self.error = ""
        self._q = queue.Queue(maxsize=500)
        self._buf = collections.defaultdict(lambda: np.zeros(0, dtype=np.float32))
        self._prob = {}          # path -> última probabilidade
        self._t = {}             # path -> quando chegou a última
        self._last_voice = {}    # path -> última vez acima do limiar
        self._card2path = {}
        self._worker = None
        self.enabled = False

    # ---------------------------------------------------------------- canais
    def wanted_paths(self):
        from engine import parse_strips
        if self.cfg.get("canais"):
            return [p for p in parse_strips(self.cfg["canais"]) if isinstance(p, str)]
        am = self.e.automix
        out = []
        members = am._members()
        for gid in am._voice_groups():
            out.extend(members.get(gid, []))
        try:
            out.extend(p for p in parse_strips(am.cfg.get("share_channels", [])) if isinstance(p, str))
        except Exception:
            pass
        return sorted(set(out))

    # ---------------------------------------------------------------- liga / desliga
    def start(self):
        if self.cfg.get("enabled"):
            self.enable(True, save=False)

    def enable(self, on, save=True):
        self.cfg["enabled"] = bool(on)
        if save:
            self.e.save_config()
        self.cap.unsubscribe("voz")
        self.enabled = False
        self._prob.clear(); self._t.clear(); self._last_voice.clear()
        if not on:
            self.error = ""
            return
        try:
            if self.model is None:
                self.model = SileroVAD()
        except Exception as ex:
            self.error = f"modelo de voz indisponível: {ex}"
            log.error(self.error)
            return
        self.model.reset()
        cmap = self.cap.card_map()
        paths = self.wanted_paths()
        self._card2path = {c: p for c, p in cmap.items() if p in paths}
        fora = [p for p in paths if p not in self._card2path.values()]
        if not self._card2path:
            self.error = "nenhum canal de voz está no mapa da placa (Configurar → Gravação multipista)"
            return
        from engine import strip_to_spec
        self.error = ("fora do mapa da placa (usando o medidor): " + ", ".join(strip_to_spec(p) for p in fora)) \
            if fora else ""
        if self._worker is None:
            self._worker = threading.Thread(target=self._loop, daemon=True)
            self._worker.start()
        self.enabled = True
        self.cap.subscribe("voz", self._on_audio, list(self._card2path))

    # ---------------------------------------------------------------- áudio
    def _on_audio(self, blocks):
        try:
            self._q.put_nowait(blocks)
        except queue.Full:
            pass

    def _loop(self):
        from scipy.signal import resample_poly
        from math import gcd
        while True:
            blocks = self._q.get()
            if not self.enabled:
                continue
            fs = self.cap.fs
            g = gcd(SR, fs)
            for c, x in blocks.items():
                p = self._card2path.get(c)
                if p is None:
                    continue
                y = resample_poly(x, SR // g, fs // g).astype(np.float32) if fs != SR else x
                buf = np.concatenate([self._buf[c], y])
                while len(buf) >= CHUNK:
                    ch, buf = buf[:CHUNK], buf[CHUNK:]
                    try:
                        prob = self.model(c, ch)
                    except Exception as ex:
                        self.error = f"detector de voz: {ex}"
                        continue
                    now = time.time()
                    self._prob[p] = prob
                    self._t[p] = now
                    if prob >= float(self.cfg["limiar"]):
                        self._last_voice[p] = now
                self._buf[c] = buf

    # ---------------------------------------------------------------- consulta (automix)
    def has(self, path):
        """Há resposta recente do detector para este canal?"""
        return self.enabled and (time.time() - self._t.get(path, 0)) < 0.5

    def speaking(self, path):
        return (time.time() - self._last_voice.get(path, 0)) <= float(self.cfg["segurar_s"])

    def probs(self):
        now = time.time()
        return {p: v for p, v in self._prob.items() if now - self._t.get(p, 0) < 0.5}

    def snapshot(self):
        from engine import strip_to_spec
        return {"enabled": self.enabled, "configured": bool(self.cfg.get("enabled")), "error": self.error,
                "limiar": self.cfg["limiar"],
                "canais": [{"canal": strip_to_spec(p), "nome": self.e.x32.name_of(p) or "",
                            "prob": round(self._prob.get(p, 0.0), 2) if self.has(p) else None,
                            "falando": self.has(p) and self.speaking(p)}
                           for p in sorted(set(self._card2path.values()))]}
