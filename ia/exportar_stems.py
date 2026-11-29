"""
Exporta um trecho de um culto gravado para testar modelos de mixagem com IA.

Gera, numa pasta de saída:
  tracks/01_Kick.wav, 02_Snare.wav, ...   os canais escolhidos, em WAV (o formato
                                           que os projetos de IA, como o automix-toolkit,
                                           esperam: arquivos numerados numa pasta)
  mix_operador.wav                         a mixagem que o operador fez naquele trecho,
                                           refeita com os faders e mutes gravados
  trecho.json                              de onde veio o trecho

Uso (na raiz do repositório):
  python ia/exportar_stems.py "PASTA_DA_GRAVACAO" --inicio 12:30 --duracao 30 \
         --canais ch:1-8 --taxa 44100 --saida teste_bateria
"""
import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from engine import parse_strips, strip_to_spec   # noqa: E402
from reproducao import parse_time                 # noqa: E402


def operator_gains(events, specs, t0, t1, fs, n):
    """Ganho linear amostra a amostra de cada canal, a partir do eventos.jsonl."""
    out = {}
    for spec in specs:
        g_db, on = 0.0, True
        times, vals = [0.0], []
        for row in events:
            t = row.get("t", 0)
            if spec in (row.get("fader") or {}) and row["fader"][spec] is not None:
                g_db = row["fader"][spec]
            if spec in (row.get("on") or {}) and row["on"][spec] is not None:
                on = row["on"][spec]
            if t <= t0:
                vals = [(0.0, g_db, on)]
            elif t < t1:
                vals.append((t - t0, g_db, on))
        if not vals:
            vals = [(0.0, g_db, on)]
        g = np.zeros(n, dtype=np.float32)
        for i, (ts, db, o) in enumerate(vals):
            a = int(ts * fs)
            b = int(vals[i + 1][0] * fs) if i + 1 < len(vals) else n
            g[a:b] = (10 ** (db / 20) if db is not None and db > -89 else 0.0) if o else 0.0
        out[spec] = g
    return out


def main():
    import soundfile as sf
    from scipy.signal import resample_poly
    from math import gcd
    ap = argparse.ArgumentParser()
    ap.add_argument("pasta")
    ap.add_argument("--inicio", default="0")
    ap.add_argument("--duracao", type=float, default=30.0, help="segundos")
    ap.add_argument("--canais", default="", help="ex.: ch:1-8 (vazio = todos os gravados)")
    ap.add_argument("--taxa", type=int, default=44100)
    ap.add_argument("--saida", required=True)
    a = ap.parse_args()

    ses = json.load(open(os.path.join(a.pasta, "sessao.json"), encoding="utf-8"))
    fs = int(ses["samplerate"])
    want = None
    if a.canais:
        want = {strip_to_spec(p) for p in parse_strips(a.canais.split(",")) if isinstance(p, str)}
    chans = [c for c in ses["canais"] if want is None or c["canal"] in want]
    if not chans:
        sys.exit("nenhum canal escolhido está na gravação")
    t0 = parse_time(a.inicio)
    t1 = t0 + a.duracao
    n = int(a.duracao * fs)
    events = []
    ep = os.path.join(a.pasta, "eventos.jsonl")
    if os.path.exists(ep):
        events = [json.loads(l) for l in open(ep, encoding="utf-8") if l.strip()]
    gains = operator_gains(events, [c["canal"] for c in chans], t0, t1, fs, n)

    os.makedirs(os.path.join(a.saida, "tracks"), exist_ok=True)
    g = gcd(a.taxa, fs)
    mix = np.zeros(n, dtype=np.float32)
    for i, c in enumerate(chans, 1):
        with sf.SoundFile(os.path.join(a.pasta, c["arquivo"])) as f:
            f.seek(min(int(t0 * fs), f.frames))
            y = f.read(n, dtype="float32", always_2d=False)
        if len(y) < n:
            y = np.concatenate([y, np.zeros(n - len(y), dtype=np.float32)])
        mix += y * gains[c["canal"]]
        out = resample_poly(y, a.taxa // g, fs // g) if a.taxa != fs else y
        nome = "".join(ch for ch in (c.get("nome") or c["canal"]) if ch.isalnum() or ch in " -_").strip() or "canal"
        sf.write(os.path.join(a.saida, "tracks", f"{i:02d}_{nome}.wav"), out.astype(np.float32), a.taxa, subtype="PCM_24")
    mix_out = resample_poly(mix, a.taxa // g, fs // g) if a.taxa != fs else mix
    peak = float(np.max(np.abs(mix_out))) or 1.0
    if peak > 0.99:
        mix_out = mix_out / peak * 0.99
    sf.write(os.path.join(a.saida, "mix_operador.wav"), mix_out.astype(np.float32), a.taxa, subtype="PCM_24")
    json.dump({"origem": os.path.abspath(a.pasta), "inicio_s": t0, "duracao_s": a.duracao,
               "canais": [c["canal"] for c in chans], "taxa": a.taxa},
              open(os.path.join(a.saida, "trecho.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"{len(chans)} canais exportados para {os.path.join(a.saida, 'tracks')} e mix_operador.wav")


if __name__ == "__main__":
    main()
