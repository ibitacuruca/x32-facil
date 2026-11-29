"""
X32 Transmissão — painel do operador.

Uso:
  python app.py                 -> abre o painel em http://localhost:8032
  python app.py --simular       -> tudo simulado (sem mesa e sem placa) p/ treinar
  python app.py --listar-audio  -> mostra as placas de áudio disponíveis
  python app.py --config outro.json
"""
import argparse
import json
import logging
import os
import sys
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

from engine import Engine

from versao import __version__

HERE = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, "frozen", False)  # True quando roda pelo instalador (PyInstaller)


def data_dir():
    """Pasta onde ficam config.json, config.simulacao.json e presets_meus.json.

    Rodando pelo código-fonte: a própria pasta do programa (como sempre foi).
    Rodando instalado: %APPDATA%\\X32 Facil, porque Arquivos de Programas não
    aceita gravação e assim a configuração sobrevive a atualizações.
    """
    if not FROZEN:
        return HERE
    d = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "X32 Facil")
    os.makedirs(d, exist_ok=True)
    return d


def ensure_config(path):
    """Na primeira vez, cria o config.json a partir do config.exemplo.json."""
    if not os.path.exists(path):
        import shutil
        shutil.copy(os.path.join(HERE, "config.exemplo.json"), path)
        print(f"Configuração nova criada em {path}")


def make_handler(engine):
    index_path = os.path.join(HERE, "web", "index.html")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(index_path, "rb") as f:
                    self._send(200, f.read(), "text/html")
            elif self.path == "/api/state":
                self._send(200, json.dumps(engine.snapshot()))
            elif self.path == "/api/presets":
                self._send(200, json.dumps(engine.presets_payload()))
            elif self.path == "/api/mixer":
                self._send(200, json.dumps(engine.mixer_snapshot()))
            else:
                self._send(404, '{"error":"não encontrado"}')

        def do_POST(self):
            if self.path != "/api/action":
                return self._send(404, '{"error":"não encontrado"}')
            try:
                n = int(self.headers.get("Content-Length", 0))
                res = engine.action(json.loads(self.rfile.read(n) or b"{}")) or {}
                self._send(200, json.dumps({"ok": True, **res}))
            except Exception as e:
                engine.say(f"Erro: {e}")
                self._send(400, json.dumps({"ok": False, "error": str(e)}))

    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--simular", action="store_true")
    ap.add_argument("--listar-audio", action="store_true")
    ap.add_argument("--sem-navegador", action="store_true")
    ap.add_argument("--reproduzir", metavar="PASTA",
                    help="modo treino tocando um culto gravado (pasta da gravação multipista)")
    ap.add_argument("--inicio", default="", help="com --reproduzir: começar em MM:SS")
    ap.add_argument("--repetir", action="store_true", help="com --reproduzir: recomeçar ao terminar")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    # acentos na janela preta do Windows (ou em saída redirecionada) não podem derrubar o programa
    for _st in (sys.stdout, sys.stderr):
        try:
            _st.reconfigure(errors="replace")
        except Exception:
            pass

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")

    if args.listar_audio:
        import sounddevice as sd
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                print(f"[{i}] {d['name']}  ({d['max_input_channels']} entradas)  api={sd.query_hostapis(d['hostapi'])['name']}")
        return

    if FROZEN and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW(f"X32 Fácil {__version__} — feche esta janela para sair")
        except Exception:
            pass
    print(f"X32 Fácil {__version__}")

    if args.config is None:
        args.config = os.path.join(data_dir(), "config.json")
        ensure_config(args.config)
    if args.reproduzir:
        args.simular = True
    config_path = args.config
    if args.simular:
        # no treino, as alterações vão para um arquivo separado e não estragam o config real
        sim_path = os.path.join(os.path.dirname(os.path.abspath(args.config)), "config.simulacao.json")
        if not os.path.exists(sim_path):
            import shutil
            shutil.copy(args.config, sim_path)
        config_path = sim_path
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)

    # já está aberto? (ex.: clicaram no atalho de novo) -> só abre o painel
    w0 = cfg.get("web", {})
    port0 = int(w0.get("port", 8032))
    import socket as _s
    probe = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
    probe.settimeout(0.5)
    already = probe.connect_ex(("127.0.0.1", port0)) == 0
    probe.close()
    if already and not args.simular:
        print(f"O programa já está aberto. Abrindo o painel em http://localhost:{port0}")
        webbrowser.open(f"http://localhost:{port0}")
        return
    if args.simular:
        cfg["x32"]["dry_run"] = True
        cfg["audio"]["simulate"] = True
        cfg.setdefault("obs", {})["dry_run"] = True
    if args.reproduzir:
        from reproducao import parse_time
        cfg["audio"]["replay"] = True
        cfg["replay"] = {"pasta": args.reproduzir, "inicio": parse_time(args.inicio), "repetir": args.repetir}

    engine = Engine(cfg, config_path)
    engine.start()

    w = cfg.get("web", {})
    host, port = w.get("host", "0.0.0.0"), int(w.get("port", 8032))
    srv = ThreadingHTTPServer((host, port), make_handler(engine))
    url = f"http://localhost:{port}"
    print(f"\n  Painel aberto em {url}  (em tablet/celular: http://IP-DESTE-PC:{port})\n  Ctrl+C para sair.\n")
    if not args.sem_navegador:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("saindo...")
        sys.exit(0)


if __name__ == "__main__":
    main()
