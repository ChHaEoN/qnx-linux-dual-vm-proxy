"""token_run.py -- run a Python databroker client with its token (sdv/vssauth).

    SDV_VSS_TOKEN_FILE=<file> python token_run.py PROGRAM [ARGS...]

Runs PROGRAM as `python PROGRAM ARGS` would, with one difference: every channel it opens with grpc.insecure_channel or
grpc.aio.insecure_channel is a TLS channel to the databroker of the token's deployment and carries `authorization: Bearer
<token>` on each call. The stack's Python clients, the two
upstream ones among them (the mock provider and the recorder take no token of their own), so need no change and no new
image: this file is mounted read-only beside them. Standard library and the program's own grpc only.

THE DATABROKER'S CERTIFICATE is the file broker.pem beside the token (broker_cert), the one certificate the channel takes.
Whoever answers on the port has to hold that certificate's key, or the handshake fails: no token has been sent then and no
value taken, and gRPC tries again until the databroker is there. There is no way back to a channel without it.

It refuses, exit 78, one line on stderr, before PROGRAM starts: no SDV_VSS_TOKEN_FILE, a file that is missing or holds no
token, a token past its end, no certificate. A channel to a host that is not loopback is refused too (ValueError in
PROGRAM): the databroker of a deployment is on this host.

The file is read again at every call, so a renewed token is used with no restart. A file that goes bad while PROGRAM runs
is said once on stderr, and the calls then go out with no token: the databroker refuses them (UNAUTHENTICATED).

Does not demonstrate: that the token is right. Only the databroker checks its signature and its rights.
"""
import base64
import json
import os
import re
import runpy
import sys
import time

TOKEN_ENV = "SDV_VSS_TOKEN_FILE"
REFUSED = 78                    # EX_CONFIG
CERT_NAME = "broker.pem"        # beside the token: the certificate of the deployment's databroker
CERT = re.compile(rb"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n")
MAX_BYTES = 8192                # a design bound, under the databroker's header limit
TOKEN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
LOOPBACK = re.compile(r"(?:127\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|localhost|\[::1\]):[0-9]{1,5}")


class BadToken(Exception):
    pass


def read_token(path):
    """The file's token, or BadToken; the text names neither the path nor the token."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as exc:
        raise BadToken("the token file cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
    text = data.decode("ascii", "replace")
    if text.endswith("\n"):
        text = text[:-1]
    if len(data) > MAX_BYTES or not TOKEN.fullmatch(text):
        raise BadToken("the token file holds no token")
    return text


def broker_cert(path):
    """The one certificate beside the token file, PEM, or BadToken; the text names no path."""
    try:
        with open(os.path.join(os.path.dirname(path), CERT_NAME), "rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as exc:
        raise BadToken("the databroker's certificate (%s, beside the token) cannot be read (%s): make the deployment again"
                       % (CERT_NAME, exc.strerror or type(exc).__name__)) from None
    if len(data) > MAX_BYTES or not CERT.fullmatch(data):
        raise BadToken("%s, beside the token, is not one certificate: make the deployment again" % CERT_NAME)
    return data


def claims(token):
    part = token.split(".")[1]
    try:
        out = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except ValueError:
        raise BadToken("the token's claims cannot be read") from None
    if not isinstance(out, dict) or isinstance(out.get("exp"), bool) or not isinstance(out.get("exp"), int):
        raise BadToken("the token names no end")
    return out


def check(path, now):
    """The databroker's certificate, once the token and it may be used; BadToken otherwise."""
    end = claims(read_token(path))["exp"]
    if end <= now:
        raise BadToken("the token ended at %s: renew the deployment (vss_auth.py renew)"
                       % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(end)))
    return broker_cert(path)


class Bearer:
    """The metadata of one call, with the token as the file holds it now."""

    def __init__(self, path):
        self.path = path
        self.said = False

    def metadata(self, given):
        out = [(k, v) for k, v in (given or ()) if k.lower() != "authorization"]
        try:
            out.append(("authorization", "Bearer " + read_token(self.path)))
        except BadToken as exc:
            if not self.said:
                self.said = True
                print("token_run: %s: calls go out with no token" % exc, file=sys.stderr, flush=True)
        else:
            self.said = False
        return out


def loopback(target):
    if not LOOPBACK.fullmatch(str(target)):
        raise ValueError("token_run: the databroker is not on loopback: a deployment's databroker is on this host")


def install(grpc, bearer, cert):
    """Replace grpc's two insecure channel makers by ones whose channels take that one certificate and carry the token."""
    secure = grpc.secure_channel
    credentials = grpc.ssl_channel_credentials(root_certificates=cert)

    class Sync(grpc.UnaryUnaryClientInterceptor, grpc.UnaryStreamClientInterceptor,
               grpc.StreamUnaryClientInterceptor, grpc.StreamStreamClientInterceptor):
        def _call(self, continuation, details, request):
            return continuation(Details(details, bearer.metadata(details.metadata)), request)

        intercept_unary_unary = intercept_unary_stream = intercept_stream_unary = intercept_stream_stream = _call

    class Details(grpc.ClientCallDetails):
        def __init__(self, given, metadata):
            for name in ("method", "timeout", "credentials", "wait_for_ready", "compression"):
                setattr(self, name, getattr(given, name, None))
            self.metadata = metadata

    def insecure_channel(target, options=None, compression=None):
        loopback(target)
        return grpc.intercept_channel(secure(target, credentials, options, compression), Sync())

    grpc.insecure_channel = insecure_channel

    aio = grpc.aio
    aio_secure = aio.secure_channel

    async def call(_self, continuation, details, request):
        return await continuation(aio.ClientCallDetails(
            method=details.method, timeout=details.timeout, metadata=aio.Metadata(*bearer.metadata(details.metadata)),
            credentials=details.credentials, wait_for_ready=details.wait_for_ready), request)

    # aio takes one kind of call per interceptor object
    kinds = [type("Aio" + base, (getattr(aio, base),), {method: call})() for base, method in (
        ("UnaryUnaryClientInterceptor", "intercept_unary_unary"), ("UnaryStreamClientInterceptor", "intercept_unary_stream"),
        ("StreamUnaryClientInterceptor", "intercept_stream_unary"), ("StreamStreamClientInterceptor", "intercept_stream_stream"))]

    def aio_insecure_channel(target, options=None, compression=None, interceptors=None):
        loopback(target)
        return aio_secure(target, credentials, options=options, compression=compression, interceptors=list(interceptors or ()) + kinds)

    aio.insecure_channel = aio_insecure_channel


def main(argv):
    if len(argv) < 2:
        print("usage: token_run.py PROGRAM [ARGS...]", file=sys.stderr)
        return 2
    path = os.environ.get(TOKEN_ENV, "")
    try:
        if not path:
            raise BadToken("%s is not set" % TOKEN_ENV)
        cert = check(path, time.time())
    except BadToken as exc:
        print("token_run: refused to start %s: %s" % (os.path.basename(argv[1]), exc), file=sys.stderr, flush=True)
        return REFUSED
    for name in [n for n in os.environ if n.upper().startswith("GRPC_")]:          # GRPC_TRACE has gRPC print each call's token
        del os.environ[name]
    import grpc
    import grpc.aio
    install(grpc, Bearer(path), cert)
    sys.argv = list(argv[1:])
    if not (sys.flags.isolated or getattr(sys.flags, "safe_path", False)):      # python PROGRAM's own first entry
        sys.path[0] = os.path.dirname(os.path.realpath(argv[1]))
    runpy.run_path(argv[1], run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
