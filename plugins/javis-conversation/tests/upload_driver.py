"""Runs the script against a test listener: python3 -I upload_driver.py <script> <host:port> [tls] [no-certificates=<file>] [<NAME>=<number>]

The script itself has no setting for the address and no hook for a test. So this file loads it as a module and changes
the one address, and without tls also the connection, before main starts. Everything else is the shipped code.
no-certificates plays a Python without root certificates on a system that has this file. NAME is a number of the script,
such as REQUEST_SECONDS, that a test makes smaller.
"""
import http.client
import importlib.util
import ssl
import sys

sys.dont_write_bytecode = True


class Plain(http.client.HTTPConnection):
    """In place of the TLS connection: the listener speaks plain HTTP."""

    def __init__(self, host, timeout, context):
        if not context.check_hostname or context.verify_mode != 2:
            raise ValueError("the certificate would not be checked")
        super().__init__(host, timeout=timeout)


spec = importlib.util.spec_from_file_location("javis_conversation", sys.argv[1])
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)
script.UPLOAD_ADDRESS = "https://" + sys.argv[2]
if "tls" not in sys.argv[3:]:
    http.client.HTTPSConnection = Plain
for name, sign, value in (a.partition("=") for a in sys.argv[3:]):
    if name == "no-certificates":
        script.SYSTEM_CERTIFICATES = value
        ssl.get_default_verify_paths = lambda: ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/none/cert.pem", "SSL_CERT_DIR", "/none/certs")
    elif sign:
        if not isinstance(getattr(script, name), int):
            raise ValueError("no such number in the script: " + name)
        setattr(script, name, int(value))
script.main([])
