"""
Automix inteligente da mesa da transmissão.

Lê os medidores de todos os canais da X32 (~20x/s) e, sobre a posição dos faders
que o operador deixou ("base"), aplica um deslocamento ("offset") por canal:

  1. Equilíbrio aprendido  — o operador toca em "Aprender" quando a mixagem está boa;
                             o automix guarda a relação entre os grupos e a mantém.
  2. Ducking por regras    — "quando VOZES estiver ativo, abaixa BANDA 3 dB", etc.
  3. Divisão de ganho      — nos microfones escolhidos, quem fala fica em 0 dB e os
                             parados descem (estilo Dugan), somando menos ruído e eco.

Tudo fica dentro de limites (padrão ±6 dB no equilíbrio) e respeita o operador: se
alguém mexer num fader (na mesa ou no painel), aquele valor vira a nova base.
"""
import math
import time
import threading
import collections
import logging

import numpy as np

from x32 import fader_to_db, db_to_fader

log = logging.getLogger("automix")

TICK = 0.05            # 20 Hz
FLOOR_WIN = 400        # 20 s de histórico para o "ruído de fundo" (vazamento) de cada canal
FLOOR_PCT = 5          # percentil: basta a voz parar 5% do tempo (respiração, entre frases) para achar o vazamento


def _lin2(db):
    return 10 ** (db / 10) if db is not None and db > -119 else 0.0


def _db10(p):
    return 10 * math.log10(p) if p > 1e-12 else -120.0


class Automix:
    DEFAULTS = {
        "enabled": False,
        "balance_groups": [],         # grupos cujo equilíbrio é mantido
        "targets": {},                # grupo -> nível relativo aprendido (dB)
        "duck_rules": [],             # [{"when": "vozes", "duck": ["banda"], "db": 3}]
        "share_channels": [],         # ['ch:17', 'ch:18'] (divisão de ganho)
        "share_range_db": 12.0,
        "max_correction_db": 6.0,
        "balance_speed_db_s": 0.5,
        "deadband_db": 1.5,
        "activity_margin_db": 10.0,      # vozes: quanto acima do vazamento para contar como "cantando/falando"
        "min_level_db": -50.0,           # vozes: nível mínimo absoluto
        "instrument_level_db": -45.0,    # instrumentos: acima disso = tocando
        "learn_seconds": 8,
    }

    def __init__(self, engine):
        self.e = engine
        self.x32 = engine.x32
        cfg = engine.cfg.setdefault("automix", {})
        for k, v in self.DEFAULTS.items():
            cfg.setdefault(k, v if not isinstance(v, (list, dict)) else type(v)(v))
        self.cfg = cfg
        self.lock = threading.RLock()

        self.base = {}          # path -> dB da base (o que o operador quer)
        self.last_sent = {}     # path -> valor bruto de fader enviado por nós
        self.ch_offset = {}     # path -> offset total aplicado agora
        self.ch_transient = {}  # path -> parte do offset que é ducking + divisão de ganho
        self.fast = {}          # path -> envelope rápido (dB)
        self.slow = {}          # path -> média lenta de energia (linear)
        self.hist = collections.defaultdict(lambda: collections.deque(maxlen=FLOOR_WIN))
        self.floor = {}         # path -> ruído de fundo adaptativo (dB)
        self.bal_offset = collections.defaultdict(float)   # grupo -> dB
        self.duck_offset = collections.defaultdict(float)  # grupo -> dB (negativo)
        self.share_offset = {}  # path -> dB
        self.group_active = {}
        self.group_level = {}
        self.learning_until = 0.0
        self._learn_acc = collections.defaultdict(list)
        self.status = "desligado"
        self._was_enabled = False

    # ---------------------------------------------------------------- ciclo
    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            t0 = time.time()
            try:
                self.tick()
            except Exception as ex:
                log.exception("automix: %s", ex)
                self.status = f"erro: {ex}"
            time.sleep(max(0.0, TICK - (time.time() - t0)))

    # ---------------------------------------------------------------- utilidades
    def _members(self):
        """grupo -> [paths de canais (ch/auxin) do grupo]"""
        out = {}
        for gid, g in self.e.groups.items():
            out[gid] = [p for p in g["strips"] if isinstance(p, str)
                        and (p.startswith("/ch/") or p.startswith("/auxin/"))]
        return out

    def _controlled(self, members):
        paths = set()
        for gid in self.cfg["balance_groups"]:
            paths.update(members.get(gid, []))
        for r in self.cfg["duck_rules"]:
            for gid in r.get("duck", []):
                paths.update(members.get(gid, []))
        from engine import parse_strips
        try:
            paths.update(p for p in parse_strips(self.cfg["share_channels"]) if isinstance(p, str))
        except Exception:
            pass
        return paths

    def _is_on(self, path):
        return self.x32.get_on(path) is not False

    def _fader_db(self, path):
        v = self.x32.state.get(self.x32.fader_addr(path))
        return None if v is None else fader_to_db(v)

    # ---------------------------------------------------------------- medição
    def _measure(self, paths):
        for p in paths:
            m = self.x32.meter_db(p)
            if m is None:
                continue
            f = self.fast.get(p, -120.0)
            # envelope: ataque rápido, release ~300 ms
            f = m if m > f else f + (m - f) * (TICK / 0.3)
            self.fast[p] = f
            # média lenta de energia (~3 s)
            self.slow[p] = self.slow.get(p, _lin2(m)) + (_lin2(m) - self.slow.get(p, _lin2(m))) * (TICK / 3.0)
            h = self.hist[p]
            h.append(f)
            if len(h) % 10 == 0 or p not in self.floor:
                self.floor[p] = float(np.percentile(h, FLOOR_PCT))

    def _voice_groups(self):
        """Grupos tratados como voz/fala: os que disparam regras de ducking.
        (Vozes têm vazamento da banda, por isso usam o 'ruído de fundo' adaptativo;
        instrumentos tocam sem parar, por isso usam nível absoluto.)"""
        return {r.get("when") for r in self.cfg["duck_rules"]}

    def _chan_active(self, p, voice=False):
        f = self.fast.get(p)
        if f is None or not self._is_on(p):
            return False
        vad = getattr(self.e, "vad", None)
        if voice and vad is not None and vad.has(p):
            # detector de voz (IA) tem resposta recente: ele decide, com o nível mínimo como trava
            return vad.speaking(p) and f > self.cfg["min_level_db"]
        if voice:
            return (f > self.cfg["min_level_db"]
                    and f > self.floor.get(p, -120.0) + self.cfg["activity_margin_db"])
        return f > self.cfg["instrument_level_db"]

    def _contribution(self, paths):
        """Nível do grupo na mixagem: medidor (pré-fader) + fader atual, sem contar o
        ducking e a divisão de ganho (assim o equilíbrio não briga com eles)."""
        tot = 0.0
        for p in paths:
            if not self._is_on(p):
                continue
            fd = self._fader_db(p)
            if fd is None or fd < -80:
                continue
            fd -= self.ch_transient.get(p, 0.0)
            tot += self.slow.get(p, 0.0) * _lin2(fd)
        return _db10(tot)

    # ---------------------------------------------------------------- passo principal
    def tick(self):
        with self.lock:
            enabled = bool(self.cfg.get("enabled"))
            members = self._members()
            all_paths = {p for ps in members.values() for p in ps}
            from engine import parse_strips
            share = [p for p in parse_strips(self.cfg["share_channels"]) if isinstance(p, str)] \
                if self.cfg["share_channels"] else []

            if not enabled:
                if self._was_enabled:
                    self._release_all()
                self._was_enabled = False
            if time.time() - self.x32.meters_t > 2.0:
                # sem medidor não decide nada: congela onde está
                self.status = "sem medidores da mesa"
                return
            self._measure(all_paths | set(share))
            voice = self._voice_groups()
            for gid, ps in members.items():
                self.group_active[gid] = any(self._chan_active(p, gid in voice) for p in ps)
                self.group_level[gid] = self._contribution(ps)

            if self.learning_until:
                for gid in self.cfg["balance_groups"]:
                    if self.group_active.get(gid) and self.group_level[gid] > -100:
                        self._learn_acc[gid].append(self.group_level[gid])
                if time.time() >= self.learning_until:
                    self._finish_learning(members)

            if enabled:
                if not self._was_enabled:
                    self._engage(self._controlled(members))
                    self._was_enabled = True
                self._update_balance(members)
                self._update_ducking()
                self._update_share(share)
                self._apply(members, share)
            self.status = "aprendendo…" if self.learning_until else ("ativo" if enabled else "desligado")

    # ---------------------------------------------------------------- regras
    def _update_balance(self, members):
        T = self.cfg.get("targets", {})
        groups = [g for g in self.cfg["balance_groups"]
                  if g in T and g in members and self.group_active.get(g) and self.group_level.get(g, -120) > -100]
        if len(groups) < 2:
            return
        # erro de cada grupo em relação à média dos ativos (o nível geral fica com o nivelador)
        dev = {g: (self.group_level[g] - T[g]) for g in groups}
        m = sum(dev.values()) / len(dev)
        lim = self.cfg["max_correction_db"]
        step = self.cfg["balance_speed_db_s"] * TICK
        for g in groups:
            err = dev[g] - m
            # a tolerância vale para a diferença entre grupos (que é ~2x o desvio da média)
            if abs(err) <= self.cfg["deadband_db"] / 2:
                continue
            d = -max(-step, min(step, err * 0.2))
            self.bal_offset[g] = max(-lim, min(lim, self.bal_offset[g] + d))

    def _update_ducking(self):
        target = collections.defaultdict(float)
        for r in self.cfg["duck_rules"]:
            if self.group_active.get(r.get("when")):
                for g in r.get("duck", []):
                    if g != r.get("when"):
                        target[g] = min(target[g], -abs(float(r.get("db", 3))))
        for g in set(target) | set(self.duck_offset):
            cur, tgt = self.duck_offset[g], target.get(g, 0.0)
            # desce em ~150 ms, volta em ~1 s
            rate = (TICK / 0.15) if tgt < cur else (TICK / 1.0)
            self.duck_offset[g] = cur + (tgt - cur) * min(1.0, rate)

    def _update_share(self, share):
        live = [p for p in share if self._is_on(p) and p in self.fast]
        if not live:
            self.share_offset = {}
            return
        vad = getattr(self.e, "vad", None)
        w = {}
        for p in live:
            w[p] = _lin2(self.fast[p])
            if vad is not None and vad.has(p) and not vad.speaking(p):
                w[p] *= 0.03          # IA diz que não é voz (é vazamento): conta ~15 dB a menos

        tot = sum(w.values())
        rng = self.cfg["share_range_db"]
        for p in live:
            tgt = max(-rng, min(0.0, _db10(w[p] / tot))) if tot > 1e-12 else max(-rng, -10 * math.log10(len(live)))
            cur = self.share_offset.get(p, 0.0)
            rate = (TICK / 0.03) if tgt > cur else (TICK / 0.5)   # abre rápido, fecha devagar
            self.share_offset[p] = cur + (tgt - cur) * min(1.0, rate)

    # ---------------------------------------------------------------- faders
    def _engage(self, paths):
        self.base.clear(); self.last_sent.clear(); self.ch_offset.clear(); self.ch_transient.clear()
        for p in paths:
            fd = self._fader_db(p)
            if fd is not None and fd > -80:
                self.base[p] = fd
        self.e.say(f"Automix LIGADO ({len(self.base)} canais)")

    def _release_all(self):
        for p, b in self.base.items():
            self.x32.set_fader_db(p, b)
        self.base.clear(); self.last_sent.clear(); self.ch_offset.clear(); self.ch_transient.clear()
        self.bal_offset.clear(); self.duck_offset.clear(); self.share_offset = {}
        self.e.say("Automix DESLIGADO — faders voltaram para onde o operador deixou")

    def _apply(self, members, share):
        g_of = {}
        for gid, ps in members.items():
            for p in ps:
                g_of.setdefault(p, []).append(gid)
        controlled = self._controlled(members)
        for p in controlled:
            cur_raw = self.x32.state.get(self.x32.fader_addr(p))
            if cur_raw is None:
                continue
            # o operador mexeu? então aquele valor é a nova base
            if p in self.last_sent and abs(cur_raw - self.last_sent[p]) > 1.5 / 1023:
                self.base[p] = fader_to_db(cur_raw) - self.ch_offset.get(p, 0.0)
            if p not in self.base:
                fd = fader_to_db(cur_raw)
                if fd <= -80:
                    continue
                self.base[p] = fd
            if not self._is_on(p):
                continue
            bal = sum(self.bal_offset.get(g, 0.0) for g in g_of.get(p, []) if g in self.cfg["balance_groups"])
            trans = sum(self.duck_offset.get(g, 0.0) for g in g_of.get(p, [])) + self.share_offset.get(p, 0.0)
            off = max(-20.0, min(6.0, bal + trans))
            trans = off - bal
            target_db = max(-90.0, min(10.0, self.base[p] + off))
            raw = db_to_fader(target_db)
            prev = self.last_sent.get(p, cur_raw)
            if abs(raw - prev) >= 0.9 / 1023:
                self.x32.send(self.x32.fader_addr(p), float(raw))
                self.last_sent[p] = raw
            elif p not in self.last_sent:
                self.last_sent[p] = cur_raw
            self.ch_offset[p] = off
            self.ch_transient[p] = trans

    # ---------------------------------------------------------------- aprender
    def learn(self):
        with self.lock:
            if not self.cfg["balance_groups"]:
                raise ValueError("escolha os grupos do equilíbrio em Configurar → Automix")
            self._learn_acc.clear()
            self.learning_until = time.time() + float(self.cfg.get("learn_seconds", 8))
            self.status = "aprendendo…"
        self.e.say("Automix: aprendendo a mixagem (deixe tocar alguns segundos)")

    def _finish_learning(self, members):
        self.learning_until = 0.0
        new = {g: float(np.median(v)) for g, v in self._learn_acc.items() if len(v) >= 10}
        if not new:
            self.e.say("Automix: nada tocou durante o aprendizado — tente de novo com a banda tocando")
            return
        self.cfg.setdefault("targets", {}).update(new)
        # a mixagem de agora vira a referência: a correção de equilíbrio passa a fazer parte da base
        for gid in new:
            corr = self.bal_offset.get(gid, 0.0)
            if corr:
                for p in members.get(gid, []):
                    if p in self.base:
                        self.base[p] += corr
                        self.ch_offset[p] = self.ch_offset.get(p, 0.0) - corr
            self.bal_offset[gid] = 0.0
        self.e.save_config()
        names = ", ".join(self.e.groups[g]["label"] for g in new if g in self.e.groups)
        self.e.say(f"Automix aprendeu o equilíbrio de: {names}")

    # ---------------------------------------------------------------- tela
    def snapshot(self):
        T = self.cfg.get("targets", {})
        groups = []
        for gid, g in self.e.groups.items():
            groups.append({
                "id": gid, "label": g["label"],
                "active": bool(self.group_active.get(gid)),
                "balance": round(self.bal_offset.get(gid, 0.0), 1) if gid in self.cfg["balance_groups"] else None,
                "duck": round(self.duck_offset.get(gid, 0.0), 1),
                "learned": gid in T,
                "in_balance": gid in self.cfg["balance_groups"],
            })
        return {
            "enabled": bool(self.cfg.get("enabled")), "status": self.status,
            "learning": max(0.0, round(self.learning_until - time.time(), 1)) if self.learning_until else 0,
            "meters_ok": time.time() - self.x32.meters_t < 2.0,
            "meters_src": self.x32.meters_src, "meters_count": self.x32.meters_count,
            "groups": groups,
            "share": [{"spec": s, "offset": round(self.share_offset.get(p, 0.0), 1)}
                      for s, p in self._share_pairs()],
            "config": {k: self.cfg[k] for k in ("balance_groups", "duck_rules", "share_channels",
                                                  "share_range_db", "max_correction_db",
                                                  "balance_speed_db_s", "instrument_level_db",
                                                  "activity_margin_db")},
        }

    def _share_pairs(self):
        from engine import parse_strips
        out = []
        for s in self.cfg["share_channels"]:
            for p in parse_strips([s]):
                if isinstance(p, str):
                    out.append((s, p))
        return out

    def save_config(self, data):
        with self.lock:
            groups = set(self.e.groups)
            self.cfg["balance_groups"] = [g for g in data.get("balance_groups", []) if g in groups]
            rules = []
            for r in data.get("duck_rules", []):
                if r.get("when") in groups and r.get("duck"):
                    rules.append({"when": r["when"], "duck": [g for g in r["duck"] if g in groups and g != r["when"]],
                                  "db": max(0.5, min(15.0, float(r.get("db", 3))))})
            self.cfg["duck_rules"] = [r for r in rules if r["duck"]]
            self.cfg["share_channels"] = [s for s in data.get("share_channels", [])
                                          if s.split(":")[0] in ("ch", "auxin")]
            for k, lo, hi in (("share_range_db", 3, 30), ("max_correction_db", 1, 12),
                              ("balance_speed_db_s", 0.1, 3), ("instrument_level_db", -70, -20),
                              ("activity_margin_db", 4, 20)):
                if k in data:
                    self.cfg[k] = max(lo, min(hi, float(data[k])))
            was = self.cfg.get("enabled")
            if was:   # reengata com a nova configuração
                self._release_all()
                self._was_enabled = False
        self.e.save_config()
        self.e.say("Automix: configuração salva")


class SimMeters:
    """Medidores falsos para o modo simulação (sem mesa): banda tocando, vozes cantando
    frases, pregador falando na cena Pregação e um guitarrista que 'aumenta o amp'."""

    def __init__(self, engine):
        self.e = engine
        self.t0 = time.time()
        self.rng = np.random.default_rng(7)
        self.guitar_boost = 0.0

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def level(self, kind, n, t):
        scene = self.e.scene
        band_on = scene not in ("pregacao", "video")
        nz = lambda: float(self.rng.normal(0, 1.2))
        if kind == "auxin":
            return (-24 + nz()) if (scene == "video" and n <= 2) else -85
        if 1 <= n <= 13:                                     # banda
            if not band_on:
                return -75 + nz()
            base = {1: -14, 2: -15, 9: -16, 10: -18 + self.guitar_boost}.get(n, -20)
            return base + nz() + 2 * math.sin(t * 2.1 + n)
        if n in (14, 15, 16, 19, 20, 21):                    # vozes cantando frases
            singing = band_on and (t % 4.5) < 3.0
            return (-15 + nz()) if singing else (-42 if band_on else -70) + nz()
        if n in (17, 18):                                    # pregador
            if scene in ("pregacao", "ministracao") and n == 17:
                return (-14 + nz()) if (t % 3.2) < 2.5 else -48 + nz()
            return (-44 if band_on else -60) + nz()
        if n in (31, 32):
            return -30 + nz()
        return -90

    def _loop(self):
        x = self.e.x32
        while True:
            t = time.time() - self.t0
            self.guitar_boost = 10.0 if t > 25 else 0.0
            x.meters["ch"] = [10 ** (self.level("ch", n, t) / 20) for n in range(1, 33)]
            x.meters["auxin"] = [10 ** (self.level("auxin", n, t) / 20) for n in range(1, 9)]
            x.meters_t = time.time()
            x.meters_count += 1
            x.meters_src = "simulado"
            time.sleep(0.05)
