"""The lockdown TLS upgrade (what happens right after «Autorizza») must work with the app loaded.

1.0.1 injected truststore into the ssl module for HTTPS; that broke this handshake and
every iPhone stayed at «Autorizza». A local server plays the iPhone, in its own process.
"""
import asyncio
import ssl
import subprocess
import sys
import textwrap

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import pawtransfer  # noqa: F401 - loading the app must not change how the iPhone connection works
from pymobiledevice3.ca import generate_pairing_cert_chain
from pymobiledevice3.service_connection import _start_tls, create_ssl_context

PHONE = textwrap.dedent('''
    import socket, ssl, sys
    l = socket.socket(); l.bind(("127.0.0.1", 0)); l.listen()
    print(l.getsockname()[1], flush=True)
    c, _ = l.accept(); c.recv(5)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(sys.argv[1])
    ctx.wrap_socket(c, server_side=True).sendall(b"pong")
''')


def test_ssl_module_untouched():
    assert ssl.SSLContext.__module__ == "ssl"


def test_lockdown_tls_upgrade(tmp_path):
    dkey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    dpub = dkey.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.PKCS1)
    hc, hk, dc, _, _ = generate_pairing_cert_chain(dpub)
    b = lambda x: x if isinstance(x, bytes) else x.encode()  # noqa: E731
    host, dev = tmp_path / "host.pem", tmp_path / "dev.pem"
    host.write_bytes(b(hc) + b(hk))
    dev.write_bytes(b(dc) + dkey.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    srv = subprocess.Popen([sys.executable, "-c", PHONE, str(dev)], stdout=subprocess.PIPE, text=True)
    try:
        port = int(srv.stdout.readline())

        async def run():
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"hello")
            await w.drain()
            await _start_tls(r, w, create_ssl_context(str(host)))
            return await asyncio.wait_for(r.read(4), 5)

        assert asyncio.run(run()) == b"pong"
    finally:
        srv.kill()
