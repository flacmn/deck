import re
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from piplayer.router import NatPmp, Opener, RouterError, UPnP, explain, kind_of


class FakeIGD:
    """A home router's UPnP side: its description, GetExternalIPAddress, and AddPortMapping/DeletePortMapping."""

    def __init__(self, external="81.2.69.160", taken=(), permanent_only=False, refuse=False):
        self.external, self.taken, self.permanent_only, self.refuse = external, set(taken), permanent_only, refuse
        self.mappings: dict[int, tuple] = {}
        igd = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body):
                self.send_response(code)
                self.send_header("Content-Type", "text/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.send(200, b"""<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>
                  <deviceType>urn:schemas-upnp-org:device:InternetGatewayDevice:1</deviceType><deviceList><device>
                  <deviceType>urn:schemas-upnp-org:device:WANDevice:1</deviceType><deviceList><device>
                  <deviceType>urn:schemas-upnp-org:device:WANConnectionDevice:1</deviceType><serviceList><service>
                  <serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>
                  <controlURL>/ctl/IPConn</controlURL></service></serviceList>
                  </device></deviceList></device></deviceList></device></root>""")

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                action = self.headers["SOAPAction"].strip('"').split("#")[1]
                f = dict(re.findall(r"<(New\w+)>([^<]*)</", body))
                ok = lambda inner="": self.send(200, (  # noqa: E731
                    '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                    f'<u:{action}Response xmlns:u="x">{inner}</u:{action}Response></s:Body></s:Envelope>').encode())
                fault = lambda code: self.send(500, f"<s:Envelope><s:Body><s:Fault><detail><UPnPError>"  # noqa: E731
                                                    f"<errorCode>{code}</errorCode></UPnPError></detail></s:Fault>"
                                                    f"</s:Body></s:Envelope>".encode())
                if action == "GetExternalIPAddress":
                    return ok(f"<NewExternalIPAddress>{igd.external}</NewExternalIPAddress>")
                if action == "AddPortMapping":
                    port = int(f["NewExternalPort"])
                    if igd.refuse:
                        return fault(606)
                    if port in igd.taken:
                        return fault(718)
                    if igd.permanent_only and f["NewLeaseDuration"] != "0":
                        return fault(725)
                    igd.mappings[port] = (f["NewInternalClient"], int(f["NewInternalPort"]), f["NewLeaseDuration"])
                    return ok()
                if action == "DeletePortMapping":
                    igd.mappings.pop(int(f["NewExternalPort"]), None)
                    return ok()
                fault(401)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.location = f"http://127.0.0.1:{self.httpd.server_address[1]}/rootDesc.xml"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def igd():
    made = []

    def make(**kw):
        made.append(FakeIGD(**kw))
        return made[-1]
    yield make
    for g in made:
        g.close()


class FakeNatPmp:
    def __init__(self, external="81.2.69.161", give=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port, self.external, self.give, self.mapped = self.sock.getsockname()[1], external, give, {}
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(64)
            except OSError:
                return
            if data[1] == 0:
                self.sock.sendto(struct.pack(">BBHI", 0, 128, 0, 1) + socket.inet_aton(self.external), addr)
            elif data[1] == 2:
                _, _, _, internal, external, life = struct.unpack(">BBHHHI", data)
                if life:
                    external = self.give or external
                    self.mapped[internal] = external
                else:
                    self.mapped.pop(internal, None)
                self.sock.sendto(struct.pack(">BBHIHHI", 0, 130, 0, 1, internal, external, life), addr)


def opener(igd_=None, pmp=None, **kw):
    kw.setdefault("public_port", 0)                         # 443 first is tested on its own below
    return Opener(8781, "192.168.1.20", gateways=[igd_.location] if igd_ else [], natpmp=pmp or NatPmp("127.0.0.1", 9,
                                                                                                         timeout=0.2), **kw)


def test_upnp_opens_the_port(igd):
    g = igd()
    op = opener(g)
    r = op.check()
    assert r.status == "ready" and r.public == "81.2.69.160:8781"
    assert g.mappings[8781] == ("192.168.1.20", 8781, "3600")
    assert "81.2.69.160" in r.message and "port 8781 open" in r.message
    op.check()                                              # renewing keeps the same port
    assert list(g.mappings) == [8781]
    op.close()
    assert g.mappings == {}


def test_upnp_asks_for_443_first(igd):
    """Wi-Fi that lets only web traffic out (campus, hotels) lets 443 through, so it's asked for first."""
    g = igd()
    op = opener(g, public_port=443)
    r = op.check()
    assert r.status == "ready" and r.public == "81.2.69.160:443"
    assert g.mappings[443] == ("192.168.1.20", 8781, "3600")
    op.check()                                              # renewing keeps 443
    assert list(g.mappings) == [443]
    op.close()
    assert g.mappings == {}


def test_upnp_443_taken_falls_back_to_the_usual_port(igd):
    g = igd(taken={443})
    op = opener(g, public_port=443)
    assert op.check().public == "81.2.69.160:8781"
    op.check()                                              # renewing stays where it is
    assert list(g.mappings) == [8781]


def test_natpmp_asks_for_443():
    pmp = FakeNatPmp()
    try:
        r = opener(pmp=NatPmp("127.0.0.1", pmp.port, timeout=0.5), public_port=443).check()
        assert r.public == "81.2.69.161:443" and pmp.mapped == {8781: 443}
    finally:
        pmp.sock.close()


def test_upnp_port_taken_by_another_device(igd):
    g = igd(taken={8781, 8782})
    r = opener(g).check()
    assert r.status == "ready" and r.public == "81.2.69.160:8783"


def test_upnp_permanent_leases_only(igd):
    g = igd(permanent_only=True)
    assert opener(g).check().status == "ready" and g.mappings[8781][2] == "0"


def test_shared_address_from_the_provider(igd):
    r = opener(igd(external="100.72.1.9")).check()
    assert r.status == "shared" and r.public is None and "provider shares" in r.message


def test_two_routers(igd):
    r = opener(igd(external="192.168.0.10")).check()
    assert r.status == "two_routers" and "bridge" in r.message


def test_router_says_no(igd):
    r = opener(igd(refuse=True)).check()
    assert r.status == "no_router" and "UPnP" in r.message and "192.168.1.20" in r.message


def test_no_router_at_all():
    assert opener().check().status == "no_router"


def test_natpmp_when_theres_no_upnp():
    pmp = FakeNatPmp(give=40000)
    try:
        op = opener(pmp=NatPmp("127.0.0.1", pmp.port, timeout=0.5))
        r = op.check()
        assert r.status == "ready" and r.public == "81.2.69.161:40000" and pmp.mapped == {8781: 40000}
        op.close()
        assert pmp.mapped == {}
    finally:
        pmp.sock.close()


def test_address_set_by_hand():
    r = Opener(8781, "192.168.1.20", manual="home.example.net:8781", gateways=[]).check()
    assert r.status == "manual" and r.public == "home.example.net:8781" and "Forward TCP 8781" in r.message


def test_kind_of():
    assert kind_of("203.0.113.7") == "unknown"              # a documentation range: not global
    assert kind_of("8.8.8.8") == "public"
    assert kind_of("100.64.0.1") == "shared" and kind_of("10.0.0.1") == "two_routers" and kind_of("x") == "unknown"


def test_every_outcome_has_words():
    for status in ("ready", "manual", "shared", "two_routers", "no_router", "checking", "off"):
        assert len(explain(status, 8781, "1.2.3.4:8781", "192.168.1.20"))      # terse, but never empty (owner, 2026-12-01)


def test_bad_description():
    with pytest.raises(RouterError):
        UPnP.from_location("http://127.0.0.1:9/nothing", timeout=0.5)
