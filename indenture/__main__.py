"""Command line: python -m indenture <command>

  init --email you@example.com [--name Jayesh]   create the database, seal indentures/001.toml, add the Owner,
                                                 issue agent tokens into var/agent_tokens.env
  serve [--port 8000]                            run the web app and agent API
  demo                                           replay the demo scenario (assistant + fund) through the gateway
  seal FILE                                      seal a new indenture version from a TOML file
  token AGENT                                    issue (rotate) a token for an agent
  verify                                         verify the ledger hash chain
"""
from __future__ import annotations

import argparse
import sys

from .config import load
from .factory import build


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m indenture")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("--email", required=True); p.add_argument("--name", default="")
    p.add_argument("--indenture", default=None)
    p = sub.add_parser("serve"); p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=8000)
    sub.add_parser("demo")
    p = sub.add_parser("seal"); p.add_argument("file")
    p = sub.add_parser("token"); p.add_argument("agent")
    sub.add_parser("verify")
    a = ap.parse_args(argv)
    s = load()

    if a.cmd == "serve":
        import uvicorn
        print(f"Indenture on {s.origin} (broker: {s.broker}). Sign in with your Owner email.")
        uvicorn.run("indenture.factory:create_app", factory=True, host=a.host, port=a.port, log_level="warning")
        return 0

    gw, owners = build(s)
    if a.cmd == "init":
        f = a.indenture or (s.indenture_dir / "001.toml")
        if not gw.indenture_versions():
            v = gw.seal(open(f).read(), by="init", base=s.indenture_dir)
            print(f"Sealed Indenture No. {gw.indenture.number}, version {v}.")
        owners.ensure(a.email, a.name)
        lines = []
        for aid in gw.indenture.agents:
            tok = gw.register_agent(aid, by="init")
            lines.append(f"INDENTURE_TOKEN_{aid.upper()}={tok}")
        tf = s.var / "agent_tokens.env"
        tf.write_text("\n".join(lines) + "\n"); tf.chmod(0o600)
        print(f"Owner: {a.email}\nAgent tokens written to {tf} (keep them secret).\nNext: python -m indenture serve")
    elif a.cmd == "seal":
        print(f"Sealed version {gw.seal(open(a.file).read(), by='cli', base=s.indenture_dir)}.")
    elif a.cmd == "token":
        print(gw.register_agent(a.agent, by="cli"))
    elif a.cmd == "verify":
        v = gw.verify_ledger()
        print(("Ledger intact: " if v["ok"] else "LEDGER BROKEN at entry ") + str(v.get("entries") if v["ok"] else v["broken_at"]))
        return 0 if v["ok"] else 1
    elif a.cmd == "demo":
        from examples.demo_scenario import run
        run(gw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
