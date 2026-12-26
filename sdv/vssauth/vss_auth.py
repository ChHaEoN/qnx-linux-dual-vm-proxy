#!/usr/bin/env python3
"""vss_auth.py -- the databroker's tokens, made per deployment (sdv/vssauth).

    vss_auth.py make DIR --feed vcan|ros|guest [--hours N] [--openssl EXE]
    vss_auth.py renew DIR [--hours N] [--openssl EXE]
    vss_auth.py check DIR [--openssl EXE]
    vss_auth.py show DIR
    vss_auth.py table

Standard library and the openssl CLI (OpenSSL >= 3.0) through sdv/ota/release.py. A deployment is one directory:

    issuer/key.pem           the Ed25519 key that signs its tokens, made here, 0600 in a 0700 directory
    broker/jwt.pub.pem       its public half
    broker/tls.key, tls.pem  the databroker's own key and its certificate for the loopback names, made here, for nothing else
    <component>/token        one token per component of the feed (access.py), no end of line
    <component>/broker.pem   that certificate again: the one a client takes, so it hands its token to this databroker only
    bin/token_run.py         the launcher the Python clients start under
    deployment.json          format, feed, the key's pin, the certificate's, when issued and when it ends: nothing secret

make    makes DIR (which must not exist) with a new key. No other key of the project is read, asked for or used: the key belongs
        to this deployment only. DIR is refused inside the repo or any git work tree.
renew   signs every token again with the deployment's key, for N hours from now. Each token is replaced by a rename, so a
        client that reads it at any moment has the old one or the new one. A databroker needs no restart: its certificate
        stays the deployment's. A stream opened
        with the old token still ends when that token does; its client then has to open it again. The launcher becomes this
        tree's: a deployment outlives a version of the platform's programs, and each start renews it.
check   every token of the deployment: there, signed by its key, not ended, its rights access.py's; the certificate: the
        deployment's, its key beside it, the same at every client. What the stack runs.
show    the feed, the end, and each component's rights. Never a token, never the key.

To take a deployment's rights away before its tokens end, remove the directory, make another and restart the databroker: a
databroker 0.7.1 has no list of revoked tokens.

THE LIFETIME is 24 hours (DEFAULT_HOURS), at most 168 (MAX_HOURS). The certificate has no such end: it is valid from
CERT_START to CERT_END, so a clock that is wrong at a start does not keep the clients from their databroker, and its life is
the deployment's, whose directory holds it. THE MODES: DIR is 0700, so no other login reaches anything in it; the token files
and the databroker's key are 0644 below it, because a container's user is not the login and has no capability, and each
container is given its own component's directory only, the databroker broker/ and no other.

Exit 0 when done, 2 when refused.

Does not demonstrate: any protection from root or from the login that owns DIR, which can read every token and the key.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
OTA = HERE.parent / "ota"
for _p in (str(HERE), str(OTA)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import access  # noqa: E402
import ota_manifest  # noqa: E402
import release  # noqa: E402
import token_run  # noqa: E402

FORMAT = 2                      # 2: with the databroker's certificate
AUDIENCE = "kuksa.val"          # the one audience databroker 0.7.1 takes (its jwt/decoder.rs)
ISSUER = "sdv-vssauth"
DEFAULT_HOURS, MAX_HOURS = 24, 168
FEEDS = access.FEEDS + ("guest",)
KEY = Path("issuer") / "key.pem"
PUBLIC = Path("broker") / "jwt.pub.pem"
TLS_KEY = Path("broker") / "tls.key"
TLS_CERT = Path("broker") / "tls.pem"
CERT_COPY = token_run.CERT_NAME
CERT_START, CERT_END = "20200101000000Z", "20991231235959Z"
CERT_NAMES = "IP:127.0.0.1,IP:::1,DNS:localhost"          # where a client may look for the databroker, and nowhere else
LAUNCHER = Path("bin") / "token_run.py"
ABOUT = "deployment.json"
TOKEN = "token"

# Inside a container: its component's directory, the databroker's, the launcher's.
IN_TOKEN_DIR = "/vss-auth/own"
IN_TOKEN = IN_TOKEN_DIR + "/" + TOKEN
IN_BROKER_DIR = "/vss-auth/broker"
IN_PUBLIC = IN_BROKER_DIR + "/" + PUBLIC.name
IN_TLS_KEY = IN_BROKER_DIR + "/" + TLS_KEY.name
IN_TLS_CERT = IN_BROKER_DIR + "/" + TLS_CERT.name
IN_CERT_COPY = IN_TOKEN_DIR + "/" + CERT_COPY
IN_LAUNCHER = "/vss-auth/token_run.py"


class Refused(Exception):
    pass


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def sign_token(component: str, key: Path, issued: int, end: int, openssl: str = "openssl", scope: Optional[str] = None) -> str:
    claims = {"sub": component, "iss": ISSUER, "aud": [AUDIENCE], "iat": issued, "exp": end, "jti": secrets.token_hex(8),
              "scope": access.scopes(component) if scope is None else scope}
    head = _b64(_json({"alg": "EdDSA", "typ": "at+jwt"})) + "." + _b64(_json(claims))
    return head + "." + _b64(release.sign_bytes(head.encode("ascii"), key, openssl))


def _write(path: Path, data: bytes, mode: int) -> None:
    """data at path through a rename, so a reader never sees half of it."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".")          # 0600, and no other renewal's
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, str(path))


def _hours(value: float) -> float:
    if not 0 < value <= MAX_HOURS:
        raise Refused("--hours is over 0 and at most %d" % MAX_HOURS)
    return value


CERT_CONF = """[ca]
default_ca = a
[a]
dir = .
database = index
new_certs_dir = .
serial = serial
default_md = sha256
policy = p
x509_extensions = e
copy_extensions = none
unique_subject = no
[p]
commonName = supplied
[req]
distinguished_name = n
prompt = no
[n]
CN = sdv databroker
[e]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = %s
"""


def _make_certificate(d: Path, openssl: str) -> None:
    """The databroker's key and its self-signed certificate. `openssl ca` is what sets both dates in OpenSSL 3.0; its files
    are in a directory of their own below the deployment's, which is removed again."""
    work = Path(tempfile.mkdtemp(prefix="cert.", dir=str(d)))
    try:
        (work / "conf").write_text(CERT_CONF % CERT_NAMES, encoding="ascii", newline="\n")
        (work / "index").write_text("", encoding="ascii")
        (work / "serial").write_text("%032x\n" % (secrets.randbits(120) | 1 << 120), encoding="ascii", newline="\n")
        for words in (["genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-out", "key"],
                      ["req", "-new", "-config", "conf", "-key", "key", "-out", "csr"],
                      ["ca", "-batch", "-config", "conf", "-selfsign", "-keyfile", "key", "-in", "csr", "-notext", "-startdate", CERT_START,
                       "-enddate", CERT_END, "-out", "cert"]):
            if release._run([openssl] + words, cwd=str(work)).returncode != 0:
                raise Refused("openssl made no certificate for the databroker (%s)" % words[0])
        cert = (work / "cert").read_bytes().replace(b"\r\n", b"\n")
        _write(d / TLS_KEY, (work / "key").read_bytes(), 0o644)
        _write(d / TLS_CERT, cert, 0o644)
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


def cert_pin(d: Path) -> str:
    try:
        return "sha256:" + hashlib.sha256((d / TLS_CERT).read_bytes()).hexdigest()
    except OSError:
        raise Refused("the deployment has no certificate for the databroker: make the deployment again") from None


def certificate_problem(d: Path, a: Dict[str, Any], openssl: str) -> Optional[str]:
    """Why the databroker's certificate may not be used, or None."""
    if cert_pin(d) != a.get("cert_pin"):
        return "the databroker's certificate is not the deployment's: make the deployment again"
    of_cert = release._run([openssl, "x509", "-in", str(d / TLS_CERT), "-noout", "-pubkey"])
    of_key = release._run([openssl, "pkey", "-in", str(d / TLS_KEY), "-pubout"])
    if of_cert.returncode or of_key.returncode or of_cert.stdout.split() != of_key.stdout.split():
        return "the databroker's key is not its certificate's: make the deployment again"
    want = (d / TLS_CERT).read_bytes()
    for comp in access.components(a["feed"]):
        copy = d / comp / CERT_COPY
        if not copy.is_file() or copy.read_bytes() != want:
            return "%s: the databroker's certificate beside the token is missing or another: make the deployment again" % comp
    return None


def _issue(d: Path, feed: str, hours: float, openssl: str) -> Dict[str, Any]:
    issued = int(time.time())
    end = issued + round(_hours(hours) * 3600)          # round: seconds / 3600 comes back whole
    key = d / KEY
    tokens = {c: sign_token(c, key, issued, end, openssl) for c in access.components(feed)}      # all signed before any is written
    pin, cert = cert_pin(d), (d / TLS_CERT).read_bytes()
    for comp, token in tokens.items():
        (d / comp).mkdir(mode=0o755, exist_ok=True)
        os.chmod(str(d / comp), 0o755)
        _write(d / comp / CERT_COPY, cert, 0o644)
        _write(d / comp / TOKEN, token.encode("ascii"), 0o644)
    about = {"format": FORMAT, "feed": feed, "key_pin": release.key_pin(key, True, openssl), "cert_pin": pin, "issued": issued, "ends": end}
    _write(d / ABOUT, _json(about) + b"\n", 0o644)
    return about


def make(directory: Any, feed: str, hours: float = DEFAULT_HOURS, openssl: str = "openssl") -> Dict[str, Any]:
    d = Path(directory).expanduser().absolute()
    if ota_manifest.inside(d, release.REPO) or release.in_work_tree(d):
        raise Refused("the deployment lies inside the repo or a git work tree: tokens and keys never enter a repo")
    if os.path.lexists(str(d)):
        raise Refused("the deployment's directory exists: renew it, or name another")
    if feed not in FEEDS:
        raise Refused("--feed is one of %s" % ", ".join(FEEDS))
    _hours(hours)
    problem = release.openssl_problem(openssl)
    if problem:
        raise Refused(problem)
    try:
        d.mkdir(mode=0o700)
    except OSError as exc:
        raise Refused("the deployment's directory cannot be made (%s)" % (exc.strerror or type(exc).__name__)) from None
    try:
        os.chmod(str(d), 0o700)
        (d / KEY).parent.mkdir(mode=0o700)
        for sub in (PUBLIC, LAUNCHER):
            (d / sub).parent.mkdir(mode=0o755)
            os.chmod(str((d / sub).parent), 0o755)
        os.close(os.open(str(d / KEY), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))      # its mode before its bytes
        if release._run([openssl, "genpkey", "-algorithm", "ed25519", "-out", str(d / KEY)]).returncode != 0:
            raise Refused("openssl made no key")
        os.chmod(str(d / KEY), 0o600)
        der = release.public_key_der(d / KEY, True, openssl)
        pem = b"-----BEGIN PUBLIC KEY-----\n" + base64.b64encode(der) + b"\n-----END PUBLIC KEY-----\n"
        _write(d / PUBLIC, pem, 0o644)
        _write(d / LAUNCHER, (HERE / "token_run.py").read_bytes(), 0o644)
        _make_certificate(d, openssl)
        return _issue(d, feed, hours, openssl)
    except BaseException:
        shutil.rmtree(str(d), ignore_errors=True)       # made by this call: never half a deployment
        raise


def _closed(d: Path) -> None:
    if os.name == "posix" and os.stat(str(d)).st_mode & 0o077:
        raise Refused("the deployment's directory is open to group or others (chmod 700)")


def about(directory: Any) -> Dict[str, Any]:
    try:
        a = json.loads((Path(directory) / ABOUT).read_text(encoding="ascii"))
    except (OSError, ValueError):
        raise Refused("the directory holds no deployment (%s)" % ABOUT) from None
    if isinstance(a, dict) and a.get("format") == 1:
        raise Refused("the deployment is from before the databroker had a certificate: make the deployment again")
    if not isinstance(a, dict) or a.get("format") != FORMAT or a.get("feed") not in FEEDS:
        raise Refused("%s is not one of this tool's" % ABOUT)
    return a


def renew(directory: Any, hours: float = DEFAULT_HOURS, openssl: str = "openssl") -> Dict[str, Any]:
    d = Path(directory).expanduser().absolute()
    a = about(d)
    _closed(d)
    bad = release.key_problems(d / KEY, True)
    if bad:
        raise Refused("; ".join(bad))
    if release.key_pin(d / KEY, True, openssl) != a.get("key_pin"):
        raise Refused("the key is not the deployment's: the databroker would refuse its tokens")
    if cert_pin(d) != a.get("cert_pin"):
        raise Refused("the databroker's certificate is not the deployment's: make the deployment again")
    a = _issue(d, a["feed"], hours, openssl)
    _write(d / LAUNCHER, (HERE / "token_run.py").read_bytes(), 0o644)
    return a


def token_problem(d: Path, component: str, openssl: str = "openssl", now: Optional[float] = None) -> Optional[str]:
    """Why the component's token may not be used, or None."""
    try:
        token = token_run.read_token(str(d / component / TOKEN))
        claims = token_run.claims(token)
    except token_run.BadToken as exc:
        return "%s: %s" % (component, exc)
    head, _dot, sig = token.rpartition(".")
    raw = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
    if not (d / PUBLIC).is_file():
        return "the deployment has no public key"
    if not release.verify_signature(head.encode("ascii"), raw, d / PUBLIC, openssl=openssl):
        return "%s: the token is not signed by the deployment's key" % component
    if claims["exp"] <= (time.time() if now is None else now):
        return "%s: the token has ended: renew the deployment (vss_auth.py renew)" % component
    if claims.get("sub") != component or claims.get("aud") != [AUDIENCE] or claims.get("scope") != access.scopes(component):
        return "%s: the token's rights are not the table's: make the deployment again" % component
    return None


def check(directory: Any, openssl: str = "openssl", now: Optional[float] = None) -> Dict[str, Any]:
    """The deployment's record when every token of its feed may be used, else Refused."""
    d = Path(directory).expanduser().absolute()
    a = about(d)
    _closed(d)
    if not (d / LAUNCHER).is_file() or (d / LAUNCHER).read_bytes() != (HERE / "token_run.py").read_bytes():
        raise Refused("the deployment's launcher is not this tree's: renew the deployment (vss_auth.py renew)")
    problem = release.openssl_problem(openssl)
    if problem:
        raise Refused(problem)
    bad = [p for p in [certificate_problem(d, a, openssl)] + [token_problem(d, c, openssl, now) for c in access.components(a["feed"])] if p]
    if bad:
        raise Refused("; ".join(bad))
    return a


# --- a container's arguments -------------------------------------------------------------------------------------------

def _ro(src: Path, dst: str) -> List[str]:
    return ["--mount", "type=bind,src=%s,dst=%s,readonly" % (src, dst)]


def broker_args(args: Sequence[str], image: str, directory: Any) -> List[str]:
    """A databroker's `docker run` with the token check on and its certificate: --insecure (no TLS) goes."""
    i = list(args).index(image)
    return (list(args[:i]) + _ro(Path(directory) / PUBLIC.parent, IN_BROKER_DIR) + [w for w in args[i:] if w != "--insecure"]
            + ["--jwt-public-key", IN_PUBLIC, "--tls-cert", IN_TLS_CERT, "--tls-private-key", IN_TLS_KEY])


def client_args(args: Sequence[str], image: str, component: str, directory: Any, program: Optional[str] = None,
                python: Optional[str] = None) -> List[str]:
    """A client's `docker run` with its own token's directory mounted and named. The directory, not the file: a renewal
    replaces the file, and a mounted file would stay the old one.

    program: the script the image's Python entry point runs; the container then starts as python, the launcher, program.
    python: the word of the command (after the image) that is the Python; the launcher goes in after it.
    Neither: the client reads SDV_VSS_TOKEN_FILE itself (the C++ ones), or is told the file in its configuration."""
    d = Path(directory)
    i = list(args).index(image)
    head, tail = list(args[:i]), list(args[i + 1:])
    head += _ro(d / component, IN_TOKEN_DIR) + ["-e", "%s=%s" % (token_run.TOKEN_ENV, IN_TOKEN)]
    if program is not None or python is not None:
        head += _ro(d / LAUNCHER, IN_LAUNCHER)
    if program is not None:
        head += ["--entrypoint", "python"]
        tail = [IN_LAUNCHER, program] + tail
    elif python is not None:
        k = tail.index(python) + 1
        tail = tail[:k] + [IN_LAUNCHER] + tail[k:]
    return head + [image] + tail


# --- the command line --------------------------------------------------------------------------------------------------

def table() -> str:
    rows = ["| component | feed | reads | writes (`provide`) | asks for (`actuate`) |", "|---|---|---|---|---|"]
    for comp, row in access.ACCESS.items():
        cells = [", ".join("`%s`" % p.replace("Vehicle.", "", 1) for p in row.get(r, ())) or "-" for r in access.RIGHTS]
        rows.append("| `%s` | %s | %s |" % (comp, ", ".join(row["feeds"]), " | ".join(cells)))
    return "\n".join(rows)


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="vss_auth.py", description="the databroker's tokens, made per deployment")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("make", "renew", "check", "show"):
        s = sub.add_parser(name)
        s.add_argument("dir")
        if name == "make":
            s.add_argument("--feed", required=True, choices=FEEDS)
        if name in ("make", "renew"):
            s.add_argument("--hours", type=float, default=DEFAULT_HOURS)
        if name != "show":
            s.add_argument("--openssl", default="openssl")
    sub.add_parser("table")
    a = p.parse_args(argv)
    if a.cmd == "table":
        print(table())
        return 0
    try:
        if a.cmd == "make":
            got = make(a.dir, a.feed, a.hours, a.openssl)
        elif a.cmd == "renew":
            got = renew(a.dir, a.hours, a.openssl)
        elif a.cmd == "check":
            got = check(a.dir, a.openssl)
        else:
            got = about(a.dir)
    except (Refused, release.ReleaseRefused) as exc:
        print("vss_auth: refused: %s" % exc, file=sys.stderr)
        return 2
    print("%s feed, tokens end %s" % (got["feed"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(got["ends"]))))
    if a.cmd == "show":
        for comp in access.components(got["feed"]):
            print("%s: %s" % (comp, access.scopes(comp)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
