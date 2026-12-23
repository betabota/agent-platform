from __future__ import annotations

import argparse
import json
import logging
import sys


def main(argv: list[str] | None = None) -> int:
    from . import db, runtime, seed
    from .config import get_settings

    p = argparse.ArgumentParser(prog="agentplatform", description="Plateforme multi-agents semi-autonome")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="créer les tables et le registre par défaut")
    sv = sub.add_parser("serve", help="lancer l'API et l'interface propriétaire")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sub.add_parser("worker", help="lancer la boucle des agents")
    sub.add_parser("run", help="faire travailler les agents jusqu'à inactivité")
    sub.add_parser("verify-audit", help="vérifier la chaîne de hachage du journal d'audit")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = get_settings()
    if args.cmd == "serve":
        import uvicorn

        from .api.app import create_app

        if not cfg.owner_token:
            print("AP_OWNER_TOKEN doit être défini", file=sys.stderr)
            return 2
        uvicorn.run(create_app(), host=args.host, port=args.port)
        return 0
    db.configure(cfg.database_url)
    db.init_db()
    with db.session_scope() as s:
        seed.seed(s)
    if args.cmd == "worker":
        runtime.worker_forever()
    elif args.cmd == "run":
        print(json.dumps({"progressed": runtime.run_until_idle()}))
    elif args.cmd == "verify-audit":
        from . import audit

        with db.session_scope() as s:
            res = audit.verify(s)
        print(json.dumps(res))
        return 0 if res["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
