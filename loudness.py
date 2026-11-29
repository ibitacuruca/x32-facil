"""
Medidor de loudness ITU-R BS.1770-4 / EBU R128 (LUFS).

  - Momentâneo  (janela de 400 ms)
  - Curto prazo (janela de 3 s)  -> usado pelo nivelador automático
  - Integrado   (com gate absoluto -70 LUFS e relativo -10 LU)
  - True peak aproximado (sobreamostragem 4x)
"""
import math
import threading
import collections
import numpy as np

try:
    from scipy.signal import lfilter, lfilter_zi, resample_poly
except ImportError:  # pragma: no cover
    lfilter = None


def k_weighting(fs: float):
    """Coeficientes dos dois estágios do filtro K (mesmas fórmulas do libebur128)."""
    f0, G, Q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    K = math.tan(math.pi * f0 / fs)
    Vh = 10 ** (G / 20)
    Vb = Vh ** 0.4996667741545416
    a0 = 1 + K / Q + K * K
    b1 = np.array([(Vh + Vb * K / Q + K * K) / a0, 2 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0])
    a1 = np.array([1.0, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0])

    f0, Q = 38.13547087602444, 0.5003270373238773
    K = math.tan(math.pi * f0 / fs)
    d = 1 + K / Q + K * K
    b2 = np.array([1.0, -2.0, 1.0])
    a2 = np.array([1.0, 2 * (K * K - 1) / d, (1 - K / Q + K * K) / d])
    return (b1, a1), (b2, a2)


def _to_lufs(ms: float) -> float:
    return -0.691 + 10 * math.log10(ms) if ms > 1e-12 else -math.inf


class LoudnessMeter:
    BLOCK = 0.1  # cada bloco tem 100 ms (sobreposição de 75 % na janela de 400 ms)

    def __init__(self, fs: int, channels: int = 2):
        if lfilter is None:
            raise RuntimeError("instale scipy: pip install scipy")
        self.fs = fs
        self.ch = channels
        (self.b1, self.a1), (self.b2, self.a2) = k_weighting(fs)
        zi1, zi2 = lfilter_zi(self.b1, self.a1), lfilter_zi(self.b2, self.a2)
        self.z1 = np.zeros((channels, len(zi1)))
        self.z2 = np.zeros((channels, len(zi2)))
        self.block_len = int(fs * self.BLOCK)
        self._buf = np.zeros((0, channels))
        self._blocks = collections.deque(maxlen=30)       # 3 s de blocos de 100 ms
        self._gating = []                                  # energias de 400 ms p/ integrado
        self._lock = threading.Lock()
        self.true_peak_db = -math.inf
        self._peak_hold = -math.inf

    def reset_integrated(self):
        with self._lock:
            self._gating.clear()
            self._peak_hold = -math.inf

    def process(self, x: np.ndarray):
        """x: float32 (amostras, canais) em -1..1"""
        x = np.asarray(x, dtype=np.float64)
        if x.ndim == 1:
            x = x[:, None]
        x = x[:, :self.ch]
        y = np.empty_like(x)
        for c in range(x.shape[1]):
            t, self.z1[c] = lfilter(self.b1, self.a1, x[:, c], zi=self.z1[c])
            y[:, c], self.z2[c] = lfilter(self.b2, self.a2, t, zi=self.z2[c])

        # true peak aproximado
        try:
            up = resample_poly(x, 4, 1, axis=0)
            pk = float(np.max(np.abs(up))) if up.size else 0.0
        except Exception:
            pk = float(np.max(np.abs(x))) if x.size else 0.0
        pk_db = 20 * math.log10(pk) if pk > 1e-9 else -math.inf

        with self._lock:
            self.true_peak_db = pk_db
            self._peak_hold = max(self._peak_hold, pk_db)
            self._buf = np.concatenate([self._buf, y])
            while len(self._buf) >= self.block_len:
                blk = self._buf[:self.block_len]
                self._buf = self._buf[self.block_len:]
                # soma da média quadrática dos canais (L e R peso 1.0)
                self._blocks.append(float(np.sum(np.mean(blk * blk, axis=0))))
                if len(self._blocks) >= 4:
                    e400 = sum(list(self._blocks)[-4:]) / 4
                    if _to_lufs(e400) > -70:
                        self._gating.append(e400)
                        if len(self._gating) > 36000 * 4:  # ~4 h
                            self._gating = self._gating[-36000 * 4:]

    def momentary(self) -> float:
        with self._lock:
            b = list(self._blocks)[-4:]
        return _to_lufs(sum(b) / len(b)) if len(b) == 4 else -math.inf

    def short_term(self) -> float:
        with self._lock:
            b = list(self._blocks)
        return _to_lufs(sum(b) / len(b)) if len(b) >= 10 else -math.inf

    def integrated(self) -> float:
        with self._lock:
            g = np.array(self._gating)
        if g.size == 0:
            return -math.inf
        rel = _to_lufs(float(g.mean())) - 10
        g2 = g[-0.691 + 10 * np.log10(g) > rel]
        return _to_lufs(float(g2.mean())) if g2.size else -math.inf

    def peak_hold(self) -> float:
        return self._peak_hold
