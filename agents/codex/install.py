"""Install selected Codex plugins via the official CLI. No model turn."""
import argparse,json,os,pathlib,subprocess,sys
from codex_location import candidates
ROOT=pathlib.Path(__file__).resolve().parents[2]
def main():
    entries=[p for p in json.loads((ROOT/"catalog.json").read_text(encoding="utf8"))["plugins"] if p["agent"]=="codex"]
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="*",choices=None,help="Plugin IDs from --list")
    parser.add_argument("--list",action="store_true")
    parser.add_argument("--all",action="store_true")
    args=parser.parse_args()
    if args.list:
        for p in entries: print(f"{p['id']:<20} {p['version']}  {p['selector']}")
        return 0
    ids=set(args.ids)
    if (args.all and ids) or (not args.all and (not ids or ids-{p["id"] for p in entries})):
        parser.error("choose --all or existing plugin IDs from --list")
    selected=[p for p in entries if args.all or p["id"] in ids]
    if os.name!="nt" or sys.version_info<(3,11):
        raise RuntimeError("Requires Windows and Python 3.11+")
    files=candidates()
    if not files:raise RuntimeError("Microsoft Store Codex desktop not found")
    cli=str(files[0])
    print("Codex CLI:",cli,flush=True)
    raw=subprocess.check_output([cli,"plugin","marketplace","list","--json"],encoding="utf8")
    registered={p["name"]:pathlib.Path(p["root"]).resolve() for p in json.loads(raw)["marketplaces"]}
    # Preflight all selected sources; existing registrations elsewhere require explicit manual migration.
    for p in selected:
        dest=(ROOT/p["path"]).resolve()
        if not dest.is_relative_to(ROOT):raise RuntimeError("Catalog path outside repository")
        market=json.loads((dest/".agents/plugins/marketplace.json").read_text(encoding="utf8"))
        if market["name"]!=p["marketplace"]:raise RuntimeError("Marketplace mismatch")
        if p["marketplace"] in registered and registered[p["marketplace"]]!=dest:
            raise RuntimeError(f"Marketplace {p['marketplace']} already points to {registered[p['marketplace']]}; see agents/codex/README.md before switching.")
    for p in selected:
        dest=(ROOT/p["path"]).resolve()
        if p["marketplace"] not in registered:
            subprocess.run([cli,"plugin","marketplace","add",str(dest),"--json"],check=True)
        subprocess.run([cli,"plugin","add",p["selector"],"--json"],check=True)
    print("Installed. Reopen Codex after active work finishes.")
    return 0
if __name__=="__main__":
    try:sys.exit(main())
    except (OSError,RuntimeError,subprocess.CalledProcessError,ValueError) as e:
        print("Installation stopped:",e,file=sys.stderr)
        sys.exit(1)
