"""Explicit environment lifecycle. No cluster or paid model is started here."""
import argparse
import json

from .settings import Settings
from . import pipeline


def main():
    parser=argparse.ArgumentParser(description="Procurement environment operator")
    commands=parser.add_subparsers(dest="command",required=True)
    commands.add_parser("bootstrap")
    commands.add_parser("refresh-metadata")
    oracle=commands.add_parser("oracle");oracle.add_argument("--output")
    audit=commands.add_parser("audit-visible");audit.add_argument("--output")
    status=commands.add_parser("status");status.add_argument("--json",action="store_true")
    run=commands.add_parser("run");run.add_argument("--cycles",type=int,default=20)
    advance=commands.add_parser("advance");advance.add_argument("--count",type=int,default=1)
    reset=commands.add_parser("reset");reset.add_argument("--confirm",action="store_true")
    serve=commands.add_parser("serve");serve.add_argument("--host",default="0.0.0.0");serve.add_argument("--port",type=int,default=8787)
    args=parser.parse_args();settings=Settings.from_env()
    if args.command=="serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(settings,initialize=True),host=args.host,port=args.port,log_level="warning")
        return
    if args.command=="audit-visible":
        from .private.audit_visible import scan
        result=scan(settings,args.output)
    elif args.command=="oracle":
        from .private.oracles import export
        result=export(settings,args.output)
    elif args.command=="refresh-metadata":
        from .metadata import refresh
        result=refresh(settings)
    elif args.command=="bootstrap":result=pipeline.bootstrap(settings)
    elif args.command=="status":result=pipeline.status(settings)
    elif args.command=="run":result=pipeline.run(settings,args.cycles)
    elif args.command=="advance":result=pipeline.advance(settings,args.count)
    else:result=pipeline.reset(settings,args.confirm)
    print(json.dumps(result,ensure_ascii=False,sort_keys=True,default=str))


if __name__=="__main__":main()
