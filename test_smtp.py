"""TLS loopback with an ephemeral certificate and dummy login, no real mail."""
import unittest, ssl, threading, socketserver, subprocess, tempfile
from pathlib import Path
from unittest.mock import patch
from email import message_from_bytes
import smtplib
from server import deliver,MAIL

class Capture(socketserver.StreamRequestHandler):
    def handle(self):
        def reply(s): self.wfile.write(s+b'\r\n')
        reply(b'220 localhost')
        while line:=self.rfile.readline():
            cmd=line.split()[0].upper()
            if cmd==b'EHLO': reply(b'250-localhost\r\n250 AUTH PLAIN')
            elif cmd==b'AUTH': reply(b'235 OK')
            elif cmd==b'DATA':
                reply(b'354 go')
                self.server.msg=message_from_bytes(b''.join(iter(self.rfile.readline,b'.\r\n')))
                reply(b'250 OK')
            elif cmd==b'QUIT':
                reply(b'221 bye')
                return
            else: reply(b'250 OK')

class SMTP(unittest.TestCase):
    def test_delivery(self):
        with tempfile.TemporaryDirectory() as t,socketserver.TCPServer(('127.0.0.1',0),Capture) as server:
            cert=str(Path(t)/'cert.pem')
            key=str(Path(t)/'key.pem')
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1','-keyout',key,'-out',cert],check=True,stderr=subprocess.DEVNULL)
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert,key)
            server.socket=ctx.wrap_socket(server.socket,server_side=True)
            threading.Thread(target=server.handle_request,daemon=True).start()
            smtp=smtplib.SMTP_SSL
            def loopback(host,port,**kw):
                kw['context'].load_verify_locations(cert)
                return smtp(*server.server_address,**kw)
            with patch('server.smtplib.SMTP_SSL',loopback),patch.dict('os.environ',{'SMTP_PASSWORD':'loopback-only'}):
                deliver(dict(id='UN-20261222-000000000001',created=1,service='trial',contact='qa@example.com',chars=0,price=0))
            self.assertEqual(server.msg['To'],MAIL)
            self.assertIn('qa@example.com',server.msg.get_payload(decode=True).decode())
