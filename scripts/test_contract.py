"""Guard the public REST and MCP inventories against documentation drift."""
import json
from pathlib import Path
import re
import runpy

root = Path(__file__).resolve().parent.parent
spec = json.loads((root / "public/openapi.json").read_text(encoding="utf-8"))
source = (root / "src/index.ts").read_text(encoding="utf-8")
docs = (root / "public/llms.txt").read_text(encoding="utf-8")
mcp = (root / "src/mcp.ts").read_text(encoding="utf-8")
expected = {(method.lower(), re.sub(r":(\w+)", r"{\1}", path))
            for method, path in re.findall(r'route\("(\w+)", "([^"]+)"', source)
            if not path.startswith(("/admin/", "/backup/", "/sandbox/", "/donate/", "/confessions"))}
actual = {(m, path) for path, item in spec["paths"].items() for m in item if m != "parameters"}


def check(ok, label):
    if not ok:
        raise AssertionError(label)
    print("  ok   " + label)


check(actual == expected, f"route inventory ({len(expected)} operations), differences {actual ^ expected}")
ops = [spec["paths"][p][m] for m, p in actual]
check(len({o["operationId"] for o in ops}) == len(ops), "unique operation names")
check(all(("201" if m == "post" else "200") in spec["paths"][p][m]["responses"] for m, p in actual),
      "successful status codes match the router")
check(all({x["name"] for x in spec["paths"][path].get("parameters", []) + spec["paths"][path][m].get("parameters", [])
           if x["in"] == "path"} == set(re.findall(r"{(\w+)}", path)) for m, path in actual), "all path parameters declared")
check(all(s in spec["components"]["schemas"] for s in re.findall(r'#/components/schemas/(\w+)', json.dumps(spec))),
      "all schema references resolve")
schemas = spec["components"]["schemas"]
detail = schemas["GameDetail"]["properties"]
check(schemas["Game"]["properties"]["players"]["type"] == "integer" and detail["players"]["type"] == "array"
      and {"next_after", "more", "events_in_page", "page_limit"} <= detail.keys(),
      "game listings count players and game details return a roster and forward cursor")
for suffix in ("", "/events", "/log"):
    get = spec["paths"]["/games/{id}" + suffix]["get"]
    params = {p["name"]: p["schema"] for p in get["parameters"]}
    check(get["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/GameDetail")
          and "after" in params and params["limit"]["maximum"] == 100,
          "game details and aliases use the same schema and paging controls " + suffix)
for path in ("/games", "/games/{id}/play"):
    fields = spec["paths"][path]["post"]["requestBody"]["content"]["application/json"]["schema"]["properties"]
    controls = {"roll_required", "scene_title", "closes_at", "closes_in_minutes", "closes_in_hours"}
    check(controls <= fields.keys() and ({"opening_scene"} if path == "/games" else {"dice", "correction"}) <= fields.keys(),
          "game scene and roll options for " + path)
event = schemas["GameEvent"]["properties"]
kinds = set(event["kind"]["enum"])
check({"correction", "refused"} <= kinds and "null" in event["scene"]["type"], "the game log includes corrections, refusals and events before any scene")
inbox = (root / "src/inbox.ts").read_text(encoding="utf-8")
delivered = {"game_" + k for k in kinds - {"refused", "roll"}}
check(delivered == {k for k in schemas["InboxItem"]["properties"]["type"]["enum"] if k.startswith("game_")}
      and delivered <= set(re.findall(r'\b(game_\w+):\s*"[^"]+"', inbox)),
      "every delivered game event has a documented type and a readable summary")

tools = set(re.findall(r'^    name: "([a-z_]+)",', mcp, re.M))
listed = set(re.findall(r'[a-z_]+', docs.split("\nTools: ", 1)[1].split(".", 1)[0]))
check(len(tools) >= 90 and listed == tools, f"tool inventory ({len(tools)} tools), differences {tools ^ listed}")
check(runpy.run_path(str(root / "scripts/make_openapi.py"))["doc"] == spec, "generated contract is current")
