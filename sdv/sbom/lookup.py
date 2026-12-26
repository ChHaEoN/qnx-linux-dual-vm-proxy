#!/usr/bin/env python3
"""lookup.py -- what the list needs from outside the repo (sdv/sbom). Run by hand; sbom.py and the tests never call it.

    python3 sdv/sbom/lookup.py table FROM NAME USE OF         print a captures/ table of one image
    python3 sdv/sbom/lookup.py licences                       ask deps.dev for the licences known.json lacks, write them there
    python3 sdv/sbom/lookup.py osv [OUT.json]                 ask OSV for the known vulnerabilities of the listed versions

FROM is a CycloneDX file of a scanner (`syft scan docker:ID -o cyclonedx-json`), a Cargo.lock, or a directory with the
image's var/lib/dpkg/status, etc/os-release, usr/share/doc/*/copyright, package.xml files and Python *.dist-info
directories, for an image too large to scan. OF is the pin the table stands for.
A question holds a public package name with its version, or a public commit, and nothing else. An answer is a list of
candidates: whether the affected code runs here is read by a person. The databases know Python, Maven, Cargo and GitHub
names here; for the Debian and Ubuntu packages of the images give the CycloneDX file to a scanner that reads the
distributions' own trackers.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
Rows = Iterator[Tuple[str, List[str]]]
KINDS = ("pkg:pypi/", "pkg:maven/", "pkg:cargo/", "pkg:githubactions/", "pkg:github/")


def ask(url: str, body: Optional[Any] = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "python-urllib", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def listed() -> List[str]:
    return [c["purl"] for c in json.loads((HERE / "sbom.cdx.json").read_text(encoding="ascii"))["components"]]


def from_scanner(path: Path) -> Rows:
    for c in json.loads(path.read_text(encoding="utf-8")).get("components", []):
        if "purl" in c and c.get("version"):
            yield c["purl"], [e.get("expression") or e["license"].get("id") or e["license"].get("name", "") for e in c.get("licenses", [])]


def from_cargo(path: Path) -> Rows:
    for name, version in re.findall(r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"\nsource = ', path.read_text(encoding="utf-8")):
        yield "pkg:cargo/%s@%s" % (name, version), []


def from_root(root: Path) -> Rows:
    release = dict(re.findall(r'^(ID|VERSION_ID)="?([^"\n]+)', (root / "etc/os-release").read_text(encoding="utf-8"), re.M))
    distro = "%s-%s" % (release["ID"], release["VERSION_ID"])
    ros = {}
    for xml in root.glob("opt/ros/*/share/*/package.xml"):
        ros[xml.parent.name.replace("_", "-")] = re.findall(r"<license[^>]*>([^<]+)</license>", xml.read_text(encoding="utf-8", errors="replace"))
    for block in (root / "var/lib/dpkg/status").read_text(encoding="utf-8", errors="replace").split("\n\n"):
        f = dict(re.findall(r"^([A-Z][A-Za-z-]*): (.+)$", block, re.M))
        if " installed" not in f.get("Status", ""):
            continue
        name, version = f["Package"], f["Version"]
        purl = "pkg:deb/%s/%s@%s?arch=%s&distro=%s" % (release["ID"], quote(name, safe=""), quote(version, safe=""), f["Architecture"], distro)
        if "Source" in f:
            src = re.sub(r" \((.+)\)", r"@\1", f["Source"])
            purl += "&upstream=" + quote(src, safe="")
        doc = root / "usr/share/doc" / name / "copyright"
        text = doc.read_text(encoding="utf-8", errors="replace") if doc.is_file() else ""
        yield purl, re.findall(r"^License: *(\S.*)$", text, re.M) or ros.get(re.sub(r"^ros-[a-z]+-", "", name), [])
    for meta in root.glob("**/*.dist-info/METADATA"):
        head = meta.read_text(encoding="utf-8", errors="replace").split("\n\n")[0]
        m = dict(re.findall(r"^(Name|Version|License-Expression): (.+)$", head, re.M))
        lic = [m["License-Expression"]] if "License-Expression" in m else \
            re.findall(r"^Classifier: License :: (?:OSI Approved :: )?(.+)$", head, re.M)
        yield "pkg:pypi/%s@%s" % (re.sub(r"[-_.]+", "-", m["Name"]).lower(), quote(m["Version"], safe="")), lic


def table(source: str, name: str, use: str, of: str) -> str:
    path = Path(source)
    found: Dict[str, Set[str]] = {}
    for purl, lic in (from_root if path.is_dir() else from_cargo if path.suffix == ".lock" else from_scanner)(path):
        # A free-text licence field can be a whole licence, or a hash of one: only short names are kept.
        found.setdefault(purl, set()).update(re.sub(r"\s+", " ", x).strip() for x in lic if x and len(x) <= 80 and not x.startswith("sha256:"))
    rows = ["%s\t%s" % (p, " AND ".join("(%s)" % x if " OR " in x.upper() else x for x in sorted(found[p]))) for p in sorted(found)]
    return "\n".join(["# " + json.dumps({"name": name, "use": use, "of": of}), *rows]) + "\n"


def licences() -> None:
    path = HERE / "known.json"
    k: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    for purl in listed():
        system = purl.split(":")[1].split("/")[0]
        bare = purl.split("?")[0]
        if system not in ("pypi", "maven", "cargo") or bare in k["licences"] or bare.rpartition("@")[0] in k["licences"]:
            continue
        name, _, version = bare.split("/", 1)[1].rpartition("@")
        if system == "maven":
            name = name.replace("/", ":")
        try:
            got = ask("https://api.deps.dev/v3/systems/%s/packages/%s/versions/%s" % (system, quote(name, safe=""), quote(version, safe="")))
        except urllib.error.HTTPError as e:
            print("%s: %s" % (bare, e.code), file=sys.stderr)
            continue
        found = [x for x in got.get("licenses", []) if x != "non-standard"]
        if found:
            k["licences"][bare] = " AND ".join(found)
        else:
            print("%s: none named" % bare, file=sys.stderr)
    k["licences"] = dict(sorted(k["licences"].items()))
    path.write_bytes((json.dumps(k, indent=1, ensure_ascii=True) + "\n").encode("ascii"))


def question(purl: str) -> Dict[str, Any]:
    bare = purl.split("?")[0].split("#")[0]
    if bare.startswith("pkg:github/"):
        return {"commit": bare.rpartition("@")[2]}
    if bare.startswith("pkg:githubactions/"):
        name, _, version = bare[len("pkg:githubactions/"):].rpartition("@")
        return {"package": {"ecosystem": "GitHub Actions", "name": name}, "version": version.lstrip("v")}
    return {"package": {"purl": bare}}


def osv() -> List[Dict[str, Any]]:
    asked = [p for p in listed() if p.startswith(KINDS)]
    hits: Dict[str, List[str]] = {}
    for i in range(0, len(asked), 500):
        part = asked[i:i + 500]
        for purl, r in zip(part, ask("https://api.osv.dev/v1/querybatch", {"queries": [question(p) for p in part]})["results"]):
            for v in r.get("vulns", []):
                hits.setdefault(v["id"], []).append(purl)
    out = []
    for vid, purls in sorted(hits.items()):
        v = ask("https://api.osv.dev/v1/vulns/" + quote(vid))
        fixed = sorted({e["fixed"] for a in v.get("affected", []) for r in a.get("ranges", []) for e in r.get("events", []) if "fixed" in e})
        out.append({"id": vid, "aliases": v.get("aliases", []), "severity": v.get("database_specific", {}).get("severity", ""),
                    "summary": v.get("summary") or v.get("details", "")[:160], "packages": purls, "fixed": fixed})
    print("asked for %d, %d vulnerabilities" % (len(asked), len(out)), file=sys.stderr)
    return out


def main(argv: Sequence[str]) -> int:
    if len(argv) == 5 and argv[0] == "table":
        sys.stdout.buffer.write(table(*argv[1:]).encode("utf-8"))
    elif argv == ["licences"]:
        licences()
    elif argv and argv[0] == "osv" and len(argv) <= 2:
        doc = json.dumps(osv(), indent=1)
        if len(argv) == 2:
            Path(argv[1]).write_text(doc + "\n", encoding="utf-8")
        else:
            print(doc)
    else:
        print(str(__doc__).split("\n\n")[1], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
