"""Away from home, with no server: the player asks the home router to open a port to it (UPnP IGD, else NAT-PMP),
learns the home's public address from the router, and says in plain words whether a phone outside can reach it.

No outside service is asked anything. The router is the only thing spoken to, so the check can tell what the router
sees (a public address, an address shared by the provider, a second router) but not whether the internet really
gets through; the phone's "Test away from home", on mobile data, is the final check (docs/away-from-home.md).
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import shutil
import re
import socket
import struct
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from xml.etree import ElementTree

SSDP = ("239.255.255.250", 1900)
IGD_TYPES = (
    "urn:schemas-upnp-org:device:InternetGatewayDevice:2",
    "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
)
WAN_SERVICES = ("WANIPConnection", "WANPPPConnection")
NATPMP_PORT = 5351
LEASE = 3600  # seconds; the player renews every half lease
SHARED = ipaddress.ip_network("100.64.0.0/10")  # carrier-grade NAT (RFC 6598)
HOME_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]  # RFC 1918
TRIES = 10  # external ports tried when the one wanted is taken by another device


class RouterError(Exception):
    pass


# ---- UPnP Internet Gateway Device


def ssdp_discover(timeout: float = 2.0) -> list[str]:
    """LOCATION URLs of the gateways that answer on the home network."""
    found: list[str] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as s:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.settimeout(timeout)
        for st in IGD_TYPES:
            msg = (
                f'M-SEARCH * HTTP/1.1\r\nHOST: {SSDP[0]}:{SSDP[1]}\r\nMAN: "ssdp:discover"\r\nMX: 1\r\nST: {st}\r\n\r\n'
            )
            try:
                s.sendto(msg.encode(), SSDP)
            except OSError:
                return found
        try:
            while True:
                data, _ = s.recvfrom(4096)
                m = re.search(rb"^location:\s*(\S+)", data, re.I | re.M)
                if m and (loc := m.group(1).decode(errors="replace")) not in found:
                    found.append(loc)
        except (TimeoutError, OSError):
            pass
    return found


class UPnP:
    def __init__(self, control_url: str, service: str):
        self.control_url, self.service = control_url, service

    @classmethod
    def from_location(cls, location: str, timeout: float = 3.0) -> UPnP:
        """Read the gateway's description and find its WAN connection service."""
        try:
            with urllib.request.urlopen(location, timeout=timeout) as r:
                root = ElementTree.fromstring(r.read())
        except (OSError, ElementTree.ParseError) as e:
            raise RouterError(f"the router's description: {e}") from None
        for el in root.iter():
            if not el.tag.endswith("service"):
                continue
            kids = {c.tag.rsplit("}", 1)[-1]: (c.text or "").strip() for c in el}
            stype = kids.get("serviceType", "")
            if any(f":{w}:" in stype for w in WAN_SERVICES) and kids.get("controlURL"):
                return cls(urllib.parse.urljoin(location, kids["controlURL"]), stype)
        raise RouterError("the router has no WAN connection service")

    def call(self, action: str, args: dict | None = None, timeout: float = 3.0) -> dict:
        body = "".join(f"<{k}>{v}</{k}>" for k, v in (args or {}).items())
        env = (
            '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{self.service}">{body}</u:{action}></s:Body></s:Envelope>'
        )
        req = urllib.request.Request(
            self.control_url,
            env.encode(),
            method="POST",
            headers={"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{self.service}#{action}"'},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                xml = r.read()
        except urllib.error.HTTPError as e:  # a UPnP fault comes back as a 500 with an error code
            m = re.search(rb"<errorCode>(\d+)</errorCode>", e.read() or b"")
            raise RouterError(f"UPnP error {m.group(1).decode() if m else e.code}") from None
        except OSError as e:
            raise RouterError(str(e)) from None
        try:
            tree = ElementTree.fromstring(xml)
        except ElementTree.ParseError:
            raise RouterError(f"the router's answer to {action} isn't XML") from None
        return {el.tag.rsplit("}", 1)[-1]: (el.text or "").strip() for el in tree.iter()}

    def external_ip(self) -> str:
        return self.call("GetExternalIPAddress").get("NewExternalIPAddress", "")

    def add(self, external: int, internal: int, client: str, lease: int = LEASE) -> None:
        args = {
            "NewRemoteHost": "",
            "NewExternalPort": external,
            "NewProtocol": "TCP",
            "NewInternalPort": internal,
            "NewInternalClient": client,
            "NewEnabled": 1,
            "NewPortMappingDescription": "flacmn deck",
            "NewLeaseDuration": lease,
        }
        try:
            self.call("AddPortMapping", args)
        except RouterError as e:
            if "725" not in str(e):  # OnlyPermanentLeasesSupported: try again without a lease
                raise
            self.call("AddPortMapping", {**args, "NewLeaseDuration": 0})

    def delete(self, external: int) -> None:
        self.call("DeletePortMapping", {"NewRemoteHost": "", "NewExternalPort": external, "NewProtocol": "TCP"})


# ---- NAT-PMP (Apple routers, and many others alongside UPnP)


def default_gateway() -> str | None:
    """The IPv4 default gateway, from the routing table."""
    try:
        with open("/proc/net/route") as f:
            for line in f.readlines()[1:]:
                p = line.split()
                if len(p) > 2 and p[1] == "00000000":
                    return socket.inet_ntoa(struct.pack("<I", int(p[2], 16)))
    except OSError:
        pass
    try:  # macOS
        out = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"gateway:\s*(\S+)", out)
        return m.group(1) if m else None
    except (OSError, subprocess.SubprocessError):
        return None


class NatPmp:
    def __init__(self, gateway: str, port: int = NATPMP_PORT, timeout: float = 1.0):
        self.addr, self.timeout = (gateway, port), timeout

    def _ask(self, msg: bytes, size: int) -> bytes:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(self.timeout)
            for _ in range(2):
                try:
                    s.sendto(msg, self.addr)
                    data, _ = s.recvfrom(64)
                except OSError:
                    continue
                if len(data) >= size and data[1] == msg[1] + 128:
                    if (rc := struct.unpack(">H", data[2:4])[0]) != 0:
                        raise RouterError(f"NAT-PMP error {rc}")
                    return data
        raise RouterError("no NAT-PMP answer")

    def external_ip(self) -> str:
        return socket.inet_ntoa(self._ask(b"\x00\x00", 12)[8:12])

    def add(self, external: int, internal: int, client: str = "", lease: int = LEASE) -> int:
        """Returns the external port the router actually gave, which may differ from the one asked for."""
        data = self._ask(struct.pack(">BBHHHI", 0, 2, 0, internal, external, lease), 16)
        return struct.unpack(">H", data[10:12])[0]

    def delete(self, internal: int) -> None:
        self._ask(struct.pack(">BBHHHI", 0, 2, 0, internal, 0, 0), 16)


# ---- what it means for the user


@dataclass
class Reach:
    status: str  # "ready", "manual", "shared", "two_routers", "no_router", "checking", "off"
    public: str | None  # "address:port" a phone away from home can use, when there is one
    ipv6: str | None  # this player's global IPv6 address, which may also work
    message: str  # plain words for the user, shown on the phone as they are

    def to_json(self) -> dict:
        return asdict(self)


def kind_of(address: str) -> str:
    """What the router's own internet address says about the connection."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "unknown"
    if ip.version == 4 and ip in SHARED:
        return "shared"
    if any(ip in n for n in HOME_NETS):
        return "two_routers"
    return "public" if ip.is_global else "unknown"


def explain(status: str, port: int, public: str | None = None, lan: str | None = None) -> str:
    """An explanation of each outcome, in the words the phone shows."""
    if status == "ready":
        return f"Away from home on: port {port} open at {public}"
    if status == "manual":
        return f"Away from home: {public}. Forward TCP {port} to the Deck ({lan})."
    if status == "shared":
        return "Unavailable: your provider shares one IPv4 address. Ask it for a public IPv4 address."
    if status == "two_routers":
        return (
            f"Two routers in the way: set the provider's box to bridge mode, or forward TCP {port} to your "
            f"router, then restart the Deck."
        )
    if status == "no_router":
        return f"Router opened no port: turn on UPnP or NAT-PMP, or forward TCP {port} to the Deck ({lan})."
    if status == "checking":
        return "Asking the router…"
    return "Away from home off"


def global_ipv6() -> str | None:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as s:
            s.connect(("2001:db8::1", 9))  # no packet is sent: this only picks the outgoing address
            ip = ipaddress.ip_address(s.getsockname()[0].split("%")[0])
            return str(ip) if ip.is_global else None
    except (OSError, ValueError):
        return None


class Opener:
    """Keeps a port open on the router for as long as the player runs, and knows what that means."""

    def __init__(
        self,
        port: int,
        lan: str | None,
        manual: str = "",
        gateways=None,
        natpmp: NatPmp | None = None,
        public_port: int = 443,
    ):
        """public_port: the port asked for on the router's outside first (443: networks that let only web traffic
        out, such as campus, hotel and office Wi-Fi, let this through); `port` and the ports after it when the router
        refuses it. 0: ask for `port` only."""
        self.port, self.lan, self.manual, self.public_port = port, lan, manual, public_port
        self._gateways = gateways  # tests pass the LOCATION URLs; normally found over SSDP
        self._natpmp = natpmp
        self.mapped: tuple[str, int] | None = None  # ("upnp" | "natpmp", external port)
        self.reach = Reach("checking", None, None, explain("checking", port))

    def check(self) -> Reach:
        """Open (or renew) the port, then describe the result. Safe to call again every half lease."""
        ipv6 = global_ipv6()
        if self.manual:
            self.reach = Reach("manual", self.manual, ipv6, explain("manual", self.port, self.manual, self.lan))
            return self.reach
        external, ext_port = None, None
        for kind in ("upnp", "natpmp"):
            try:
                if kind == "upnp":
                    locs = self._gateways if self._gateways is not None else ssdp_discover()
                    if not locs:
                        continue
                    gw = UPnP.from_location(locs[0])
                    external = gw.external_ip()
                    ext_port = self._upnp_map(gw)
                else:
                    pmp = self._natpmp or (NatPmp(g) if (g := default_gateway()) else None)
                    if pmp is None:
                        continue
                    external = pmp.external_ip()
                    want = self.mapped[1] if self.mapped and self.mapped[0] == kind else (self.public_port or self.port)
                    ext_port = pmp.add(want, self.port)  # NAT-PMP answers with the port it gave, maybe another
                self.mapped = (kind, ext_port)
                break
            except RouterError:
                ext_port = None
                continue
        kind = kind_of(external) if external else None
        if kind == "shared" or kind == "two_routers":
            status = kind
        elif ext_port and kind == "public":
            status = "ready"
        else:
            status = "no_router"
        public = f"{external}:{ext_port}" if status == "ready" else None
        self.reach = Reach(status, public, ipv6, explain(status, self.port, public, self.lan))
        return self.reach

    def _upnp_map(self, gw: UPnP) -> int:
        start = self.mapped[1] if self.mapped and self.mapped[0] == "upnp" else self.port
        if self.public_port and start == self.port:  # not mapped yet, or mapped on the fallback: 443 first
            try:
                gw.add(self.public_port, self.port, self.lan or "")
                return self.public_port
            except RouterError:  # taken (718), or the router won't map a low port: the usual one
                pass
        elif self.public_port and start == self.public_port:
            try:
                gw.add(start, self.port, self.lan or "")
                return start
            except RouterError:
                start = self.port
        last = None
        for ext in range(start, start + TRIES):
            try:
                gw.add(ext, self.port, self.lan or "")
                return ext
            except RouterError as e:
                last = e
                if "718" not in str(e):  # ConflictInMappingEntry: another device has it; try the next
                    raise
        raise last or RouterError("no free port")

    def close(self) -> None:
        if not self.mapped:
            return
        kind, ext = self.mapped
        try:
            if kind == "upnp":
                locs = self._gateways if self._gateways is not None else ssdp_discover()
                if locs:
                    UPnP.from_location(locs[0]).delete(ext)
            elif pmp := self._natpmp or (NatPmp(g) if (g := default_gateway()) else None):
                pmp.delete(self.port)
        except RouterError:
            pass
        self.mapped = None


def make_certificate(folder: str) -> tuple[str, str]:
    """This player's own TLS certificate and key, made once with openssl and kept. The phone pins the certificate's
    fingerprint when it pairs at home, so no certificate authority or domain name is needed."""
    os.makedirs(folder, exist_ok=True)
    crt, key = os.path.join(folder, "player.crt"), os.path.join(folder, "player.key")
    if not (os.path.exists(crt) and os.path.exists(key)):
        if shutil.which("openssl"):
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-days",
                    "36500",
                    "-subj",
                    "/CN=flacmn deck",
                    "-keyout",
                    key,
                    "-out",
                    crt,
                ],
                check=True,
                capture_output=True,
                timeout=60,
            )
        else:  # Windows has no openssl: the `server` extra's cryptography
            _certificate_in_python(crt, key)
        with contextlib.suppress(OSError):
            os.chmod(key, 0o600)
    return crt, key


def _certificate_in_python(crt: str, key: str) -> None:
    try:
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError as e:
        raise RuntimeError("away from home needs openssl or the cryptography package (pip install cryptography)") from e
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "flacmn deck")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(k.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=36500))
        .sign(k, hashes.SHA256())
    )
    fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(
            k.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
            )
        )
    with open(crt, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
