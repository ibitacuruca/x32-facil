"""
Atualização automática pelo GitHub (Releases de ibitacuruca/x32-facil).

- Procura versão nova ao abrir o programa e a cada 6 horas (só lê a página
  pública de Releases; nada sobre a igreja é enviado).
- O botão "Atualizar agora" baixa o instalador, confere o tamanho e o SHA-256
  publicado pelo GitHub, fecha o programa e roda o instalador em modo silencioso.
  O instalador reabre o programa no fim. A configuração não é tocada.
- Por segurança, não atualiza com o master aberto ou com gravação em andamento:
  atualizar fecha o programa, e isso não pode acontecer no meio do culto.
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from versao import __version__

log = logging.getLogger("atualizacao")

REPO = "ibitacuruca/x32-facil"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"
CHECK_EVERY_S = 6 * 3600
UA = "X32-Facil-atualizador"


def parse_version(v):
    """'v1.10.2' -> (1, 10, 2); textos estranhos viram (0,)."""
    nums = re.findall(r"\d+", str(v).split("-")[0])
    return tuple(int(n) for n in nums[:3]) or (0,)


def is_newer(remote, local=__version__):
    return parse_version(remote) > parse_version(local)


def pick_asset(release):
    for a in release.get("assets", []):
        n = a.get("name", "")
        if n.lower().endswith(".exe") and "instalador" in n.lower():
            return a
    return None


class Updater:
    def __init__(self, engine):
        self.e = engine
        self.frozen = bool(getattr(sys, "frozen", False))
        self.latest = None          # {"version", "notes", "url", "size", "sha256", "name", "page"}
        self.checked_at = 0.0
        self.error = ""
        self.state = "idle"         # idle | checking | downloading | installing
        self.progress = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ procurar
    def start(self):
        if self.e.cfg.get("atualizacao", {}).get("procurar", True):
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        time.sleep(10)
        while True:
            self.check()
            time.sleep(CHECK_EVERY_S)

    def check(self):
        with self._lock:
            if self.state not in ("idle",):
                return
            self.state = "checking"
        try:
            req = urllib.request.Request(API, headers={"User-Agent": UA,
                                                       "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                rel = json.load(r)
            asset = pick_asset(rel)
            digest = (asset or {}).get("digest") or ""
            self.latest = {
                "version": str(rel.get("tag_name", "")).lstrip("vV"),
                "notes": (rel.get("body") or "")[:2000],
                "page": rel.get("html_url") or PAGE,
                "name": asset["name"] if asset else "",
                "url": asset["browser_download_url"] if asset else "",
                "size": asset.get("size", 0) if asset else 0,
                "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else "",
            }
            self.error = ""
            if self.available():
                self.e.say(f"Versão nova disponível: {self.latest['version']} (você tem {__version__})")
        except Exception as ex:
            self.error = f"não consegui procurar atualização: {ex}"
            log.info(self.error)
        finally:
            self.checked_at = time.time()
            self.state = "idle"

    def available(self):
        return bool(self.latest and self.latest["url"] and is_newer(self.latest["version"]))

    # ------------------------------------------------------------ instalar
    def blockers(self):
        out = []
        try:
            from engine import finite
            if finite(self.e.x32.get_fader_db(self.e.agc_path), -90.0) > -40 and not self.e.x32.dry_run:
                out.append("feche o master")
        except Exception:
            pass
        if self.e.recorder.recording:
            out.append("pare a gravação multipista")
        return out

    def install(self):
        if not self.available():
            raise ValueError("não há versão nova para instalar")
        b = self.blockers()
        if b:
            raise ValueError("antes de atualizar, " + " e ".join(b) +
                             " (atualizar fecha o programa por alguns segundos)")
        if not self.frozen or os.name != "nt":
            raise ValueError("a atualização automática só funciona no programa instalado no Windows. "
                             f"Baixe em {self.latest['page']} ou use git pull.")
        with self._lock:
            if self.state != "idle":
                raise ValueError("já está atualizando")
            self.state = "downloading"
        threading.Thread(target=self._download_and_run, daemon=True).start()

    def _download_and_run(self):
        info = self.latest
        try:
            dest = os.path.join(tempfile.gettempdir(), info["name"] or "X32Facil-Instalador.exe")
            req = urllib.request.Request(info["url"], headers={"User-Agent": UA})
            h = hashlib.sha256()
            got = 0
            with urllib.request.urlopen(req, timeout=60) as r, open(dest + ".part", "wb") as f:
                total = int(r.headers.get("Content-Length") or info["size"] or 0)
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk); h.update(chunk); got += len(chunk)
                    self.progress = got / total if total else 0.0
            if info["size"] and got != info["size"]:
                raise IOError(f"download incompleto ({got} de {info['size']} bytes)")
            if info["sha256"] and h.hexdigest().lower() != info["sha256"].lower():
                raise IOError("o arquivo baixado não confere (SHA-256 diferente)")
            os.replace(dest + ".part", dest)
            self.state = "installing"
            self.e.say(f"Instalando a versão {info['version']}… o programa vai fechar e abrir de novo")
            time.sleep(1.5)                       # deixa o painel mostrar a mensagem
            subprocess.Popen([dest, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                             close_fds=True)
            time.sleep(1.0)
            os._exit(0)                           # libera os arquivos para o instalador
        except Exception as ex:
            self.error = f"falha na atualização: {ex}"
            self.e.say(self.error)
            self.state = "idle"

    # ------------------------------------------------------------ tela
    def snapshot(self):
        L = self.latest or {}
        return {"current": __version__, "latest": L.get("version"), "available": self.available(),
                "notes": L.get("notes", ""), "page": L.get("page", PAGE), "state": self.state,
                "progress": round(self.progress, 3), "error": self.error, "frozen": self.frozen,
                "blockers": self.blockers() if self.available() else [],
                "checked_at": self.checked_at}
