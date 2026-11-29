"""
Compara mixagens (WAV) pela loudness: LUFS integrado, faixa de variação (curto prazo)
e true peak. Útil para pôr lado a lado a mix do operador e as mixes feitas pela IA.

Uso:  python ia/comparar.py teste_bateria/mix_operador.wav mix.wav [mais.wav ...]
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from loudness import LoudnessMeter   # noqa: E402


def analyse(path):
    import soundfile as sf
    x, fs = sf.read(path, dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    m = LoudnessMeter(fs, 2)
    hop = int(fs * 0.1)
    shorts = []
    for i in range(0, len(x), hop):
        m.process(x[i:i + hop, :2])
        s = m.short_term()
        if s is not None and np.isfinite(s) and s > -70:
            shorts.append(s)
    lra = float(np.percentile(shorts, 95) - np.percentile(shorts, 10)) if len(shorts) > 10 else float("nan")
    from scipy.signal import resample_poly
    tp = float(np.max(np.abs(resample_poly(x, 4, 1, axis=0)))) if len(x) else 0.0
    return m.integrated(), lra, 20 * np.log10(max(tp, 1e-9))


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(f"{'arquivo':40s} {'LUFS int.':>10s} {'variação LU':>12s} {'true peak':>10s}")
    for p in sys.argv[1:]:
        i, lra, tp = analyse(p)
        print(f"{os.path.basename(p)[:40]:40s} {i:10.1f} {lra:12.1f} {tp:10.1f}")


if __name__ == "__main__":
    main()
