"""Ensure catalog selectors, versions and local install paths match manifests."""
import json, pathlib, re, sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
def validate():
 data=json.loads((ROOT/"catalog.json").read_text(encoding="utf8"))
 assert data["schema_version"]==1
 seen=set()
 for p in data["plugins"]:
    key=(p["agent"],p["id"])
    assert key not in seen, f"Duplicate plugin {key}"
    seen.add(key)
    dest=(ROOT/p["path"]).resolve()
    assert dest.is_relative_to(ROOT) and dest.is_dir(), key
    if p["agent"]=="codex":
        market=json.loads((dest/".agents/plugins/marketplace.json").read_text(encoding="utf8"))
        assert market["name"]==p["marketplace"]
        slug,market_name=p["selector"].split("@")
        assert market_name==market["name"]
        entry=next(x for x in market["plugins"] if x["name"]==slug)
        assert entry["source"]["source"]=="local"
        plug=(dest/entry["source"]["path"]).resolve()
        assert plug.is_relative_to(dest)
        man=json.loads((plug/".codex-plugin/plugin.json").read_text(encoding="utf8"))
        assert man["name"]==slug and man["version"]==p["version"],key
        assert (plug/man["mcpServers"]).is_file()
        for icon in ("logo","composerIcon"):
            assert (plug/man["interface"][icon]).is_file()
        assert (plug/"README.md").is_file()
        print(f"OK {p['selector']} {p['version']}")
    else:
        assert (dest/"README.md").is_file(),key
 tool_keys=set()
 for t in data.get("tools", []):
    key=(t["category"],t["id"])
    assert key not in tool_keys, key
    tool_keys.add(key)
    dest=(ROOT/t["path"]).resolve()
    assert dest.is_relative_to(ROOT) and dest.is_dir(), key
    assert (dest/"README.md").is_file(), key
    if t["category"]=="userscript":
        script=(dest/t["script"]).resolve()
        assert script.is_relative_to(dest) and script.is_file(), key
        header=script.read_text(encoding="utf-8-sig").split("// ==/UserScript==",1)[0]
        assert "// ==UserScript==" in header, key
        version=re.search(r"^//\s*@version\s+(\S+)\s*$",header,re.M)
        assert version and version.group(1)==t["version"], key
        assert script.name.endswith(".user.js"), key
    print(f"OK tool {t['id']} {t['version']}")
 print(f"{len(seen)} plugin entries and {len(tool_keys)} standalone tools validated.")
if __name__=="__main__":validate()
