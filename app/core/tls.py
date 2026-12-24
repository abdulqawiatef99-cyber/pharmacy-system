"""HTTPS inside the program itself (owner 21/12/2026): a certificate authority that belongs to the pharmacy.

Why here: the phone camera (getUserMedia, BarcodeDetector) is allowed on a secure origin only, and the program
is sold to other pharmacies, so the answer cannot be a Chrome flag on one phone, a tunnel, or an outside
program (Caddy, nginx, mkcert): the program serves the shop network on a second port with TLS, from a root
certificate it makes itself on this PC, kept in the data folder. The phone trusts that root once
(docs/SECURITY.md, «LAN exposure»).

Two listeners in one process, never one:
- the plain port stays exactly as it is, for the device itself: the cashier window on both PCs, the launcher's
  health check (`launcher.running`, `healthy_boot`), and the installer's `ServerAnswers` all talk http to
  127.0.0.1. A single TLS listener would break all three, i.e. the door and every smart update (the candidate
  health check fails and the launcher rolls back);
- the shop network gets https on its own port. Nothing is exposed outside: no port forwarding, no tunnel, no
  cloud service, no account, no money.

The authority is created once and reused. A damaged file is a loud failure, never a quiet new authority (every
phone would have to trust a new one) and never a quiet fall back to plain http on the shop network.
"""
from __future__ import annotations

import datetime
import ipaddress
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .messages import msg

LOG = logging.getLogger("pharmacy.tls")

# What this authority may ever sign: the shop's own network and nothing else. A root with no name constraints
# can sign a certificate for any site in the world, so if its key ever left this PC, whoever held it could stand
# between the owner's phones and any website with a certificate they already trust. With these the certificate
# is refused for anything outside them, whatever the key is used for (docs/SECURITY.md).
# The same ranges the Host check calls the shop's own network (hostcheck.LAN_NETS): RFC 1918, carrier NAT,
# IPv6 ULA and link-local, plus loopback. Nothing routable on the public internet.
LOCAL_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
              "127.0.0.0/8", "::1/128", "fc00::/7", "fe80::/10")
# `local` is mDNS: a name that never exists on the internet. Written without a leading dot: it covers every name under
# it (RFC 5280), and a strict verifier refuses the whole certificate for the dotted form (security review 22/12/2026).
LOCAL_NAMES = ("localhost", "local")

CA_DAYS = 3650          # ten years: the root is the one thing the phones keep trusting
SERVER_DAYS = 397       # under the 398-day limit browsers apply to a server certificate
RENEW_BEFORE_DAYS = 30  # a certificate this close to expiry is reissued at start, not in the middle of a shift
KEY_BITS = 2048
DEFAULT_PORT = 8443
CA_NAME = "pharmacy-root-ca.crt"
ROOT_CERT = "root-ca.crt"
ROOT_KEY = "root-ca.key"
SERVER_CERT = "server.crt"
SERVER_KEY = "server.key"


class TlsError(Exception):
    """The certificate material cannot be used. The caller stops the shop-network listener and says so; the
    plain port for the device keeps working, and nothing is ever served in plain on the shop network instead."""


@dataclass(frozen=True)
class Material:
    folder: Path
    root_cert: Path
    root_key: Path
    cert: Path
    key: Path
    hosts: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()      # names the owner set that the certificate cannot carry (never a failure)


def folder_of(data_dir) -> Path:
    """Beside the program's own data, `data/tls`. It is NOT inside a backup: `backup.create` writes the database,
    the E-Stock archive and the attachments only. A restore onto a new PC therefore makes a new authority, and
    every phone installs the certificate once more (docs/BACKUP.md, «the certificate»)."""
    return Path(data_dir) / "tls"


def normalise_hosts(hosts) -> tuple[str, ...]:
    """Every name and address the certificate must cover, lower-case, no duplicates, no port."""
    out: list[str] = []
    if isinstance(hosts, str):          # one address, not its letters
        hosts = (hosts,)
    for h in hosts or ():
        h = str(h).strip().lower().strip("[]")
        if not h or h in out:
            continue
        out.append(h)
    for must in ("localhost", "127.0.0.1", "::1"):
        if must not in out:
            out.append(must)
    return tuple(out)


def _write_key(path: Path, key) -> None:
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                       serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    try:
        os.chmod(path, 0o600)          # 0600 where the filesystem has it; on Windows a no-op, see SECURITY.md
    except OSError:
        pass


def _read_cert(path: Path) -> x509.Certificate:
    try:
        return x509.load_pem_x509_certificate(path.read_bytes())
    except (OSError, ValueError) as e:
        raise TlsError(msg("net.tls_root_unreadable" if path.name == ROOT_CERT else "net.tls_server_unreadable",
                           file=path.name)) from e


def _read_key(path: Path):
    try:
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as e:
        raise TlsError(msg("net.tls_key_unreadable", file=path.name)) from e


def _subject(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Pharmacy Platform"),
                      x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _permitted(host: str) -> bool:
    ip = ipaddress.ip_address(host)
    return any(ip in ipaddress.ip_network(n) for n in LOCAL_NETS)


def _local_name(value: str) -> bool:
    """A name this authority may sign for: `localhost`, or a name under `.local` (mDNS, which never exists on
    the internet). Anything else — a real domain — is not added to the permitted set and is refused."""
    v = str(value).strip().lower().rstrip(".")
    return v == "localhost" or v.endswith(".local")


def _permitted_host(host: str) -> bool:
    return _permitted(host) if _is_ip(host) else _local_name(host)


def _constraints() -> x509.NameConstraints:
    """The names this authority may sign for: the private ranges it serves, and the local names only. Nothing
    a caller passes can widen this (review 22/12): a host name is never added, only `localhost` and `local`."""
    names = [x509.DNSName(n) for n in LOCAL_NAMES]
    nets = [x509.IPAddress(ipaddress.ip_network(n)) for n in LOCAL_NETS]
    return x509.NameConstraints(permitted_subtrees=names + nets, excluded_subtrees=None)


def _create_root(folder: Path, now: datetime.datetime) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
    name = _subject("Pharmacy Platform Local CA")
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=CA_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                         crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(_constraints(), critical=True)      # critical: a client that cannot read it refuses
            .sign(key, hashes.SHA256()))
    root_cert, root_key = folder / ROOT_CERT, folder / ROOT_KEY
    _write_key(root_key, key)
    root_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    LOG.warning("tls: a new certificate authority for this pharmacy was created in %s", folder)
    return root_cert, root_key


def _load_or_create_root(folder: Path, now: datetime.datetime) -> tuple[Path, Path]:
    root_cert, root_key = folder / ROOT_CERT, folder / ROOT_KEY
    have_cert, have_key = root_cert.is_file(), root_key.is_file()
    if not have_cert and not have_key:
        return _create_root(folder, now)
    if have_cert != have_key:
        raise TlsError(msg("net.tls_root_incomplete"))
    cert = _read_cert(root_cert)
    _read_key(root_key)
    if not isinstance(cert.public_key(), rsa.RSAPublicKey):
        raise TlsError(msg("net.tls_root_not_ca"))
    try:
        ca = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound:
        ca = None
    if ca is None or not ca.ca:
        raise TlsError(msg("net.tls_root_not_ca"))
    if cert.not_valid_after_utc <= now:
        raise TlsError(msg("net.tls_root_expired"))
    return root_cert, root_key


def _san_names(hosts) -> list:
    out = []
    for h in hosts:
        try:
            out.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            out.append(x509.DNSName(h))
    return out


def _issue_server(folder: Path, root_cert: Path, root_key: Path, hosts, now: datetime.datetime) -> tuple[Path, Path]:
    ca = _read_cert(root_cert)
    ca_key = _read_key(root_key)
    key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
    # The subject's name must itself be inside the root's permitted names: OpenSSL also reads the CN as a name
    # and refuses an IP there under a DNS constraint, so the program's certificate is named after `localhost`
    # (always in `hosts`, normalise_hosts adds it) and never after an address.
    common = next((h for h in hosts if not _is_ip(h)), "localhost")
    cert = (x509.CertificateBuilder()
            .subject_name(_subject(common)).issuer_name(ca.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=SERVER_DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=True,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName(_san_names(hosts)), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    cert_path, key_path = folder / SERVER_CERT, folder / SERVER_KEY
    _write_key(key_path, key)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def cert_hosts(cert: x509.Certificate) -> tuple[set, set]:
    """(names, addresses) the certificate covers. An old certificate without the extension covers nothing."""
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return set(), set()
    names = {str(n).lower().rstrip(".") for n in san.get_values_for_type(x509.DNSName)}
    ips = {str(ipaddress.ip_address(str(i))) for i in san.get_values_for_type(x509.IPAddress)}
    return names, ips


def covers(cert: x509.Certificate, hosts) -> bool:
    names, ips = cert_hosts(cert)
    for h in hosts:
        if _is_ip(h):
            if str(ipaddress.ip_address(h)) not in ips:
                return False
        elif h.lower().rstrip(".") not in names:
            return False
    return True


def _signed_by(cert: x509.Certificate, ca: x509.Certificate) -> bool:
    try:
        ca.public_key().verify(cert.signature, cert.tbs_certificate_bytes, padding.PKCS1v15(),
                               cert.signature_hash_algorithm)
        return cert.issuer == ca.subject
    except Exception:               # a foreign or damaged signature: not ours, never used
        return False


def _key_matches(cert: x509.Certificate, key) -> bool:
    a = cert.public_key().public_bytes(serialization.Encoding.DER,
                                       serialization.PublicFormat.SubjectPublicKeyInfo)
    b = key.public_key().public_bytes(serialization.Encoding.DER,
                                      serialization.PublicFormat.SubjectPublicKeyInfo)
    return a == b


def prepare(data_dir, hosts, *, now: datetime.datetime | None = None) -> Material:
    """The certificate material for this PC, made on first run and reused after that.

    A damaged file raises TlsError: a new authority made quietly would leave every phone trusting a root that
    no longer exists, and a quiet plain-http shop network is worse than no shop network at all."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    wanted = normalise_hosts(hosts)
    # An address outside the shop's network is a hard stop: a certificate for it would be refused by the phone
    # anyway, so it is said here, before any file is written. A *name* the owner set (PHARM_ALLOWED_HOSTS) is
    # different: it is skipped, the certificate is issued for the rest, and the screen names it, because one
    # unusual name must not take the shop network down (Codex on 886).
    outside = [h for h in wanted if _is_ip(h) and not _permitted(h)]
    if outside:
        raise TlsError(msg("net.tls_address_not_local", address="، ".join(outside)))
    skipped = tuple(h for h in wanted if not _permitted_host(h))
    wanted = tuple(h for h in wanted if h not in skipped)
    folder = folder_of(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    root_cert, root_key = _load_or_create_root(folder, now)
    cert_path, key_path = folder / SERVER_CERT, folder / SERVER_KEY
    have_cert, have_key = cert_path.is_file(), key_path.is_file()
    if not have_cert and not have_key:
        cert_path, key_path = _issue_server(folder, root_cert, root_key, wanted, now)
        LOG.info("tls: server certificate issued for %s", ", ".join(wanted))
    elif have_cert != have_key:
        raise TlsError(msg("net.tls_server_incomplete"))
    else:
        cert, key = _read_cert(cert_path), _read_key(key_path)
        if not _key_matches(cert, key):
            raise TlsError(msg("net.tls_server_key_mismatch"))
        if not _signed_by(cert, _read_cert(root_cert)):
            raise TlsError(msg("net.tls_server_foreign"))
        left = cert.not_valid_after_utc - now
        if not covers(cert, wanted) or left <= datetime.timedelta(days=RENEW_BEFORE_DAYS):
            # a new address on the router (a restart, another pharmacy, another PC) or a certificate near its
            # end: reissued from the same root, so no phone has to trust anything new
            cert_path, key_path = _issue_server(folder, root_cert, root_key, wanted, now)
            LOG.info("tls: server certificate reissued for %s", ", ".join(wanted))
    return Material(folder=folder, root_cert=root_cert, root_key=root_key, cert=cert_path, key=key_path,
                    hosts=wanted, skipped=skipped)


@dataclass
class MobileHttps:
    """What the app knows about the shop-network listener. Built before the app, switched on after the listener
    actually answers: until then no phone is redirected to a port that is not there."""
    port: int = DEFAULT_PORT
    plain_port: int | None = None      # the program's ordinary port, for a page that has to go back to it
    material: Material | None = None
    active: bool = False
    error: str | None = None
    _listener: "TlsListener | None" = field(default=None, repr=False)

    @property
    def skipped(self) -> tuple[str, ...]:
        return self.material.skipped if self.material is not None else ()

    def start(self, app, *, host: str = "0.0.0.0", log_config=None) -> bool:
        if self.material is None:
            return False
        self._listener = TlsListener(app, self.material, host=host, port=self.port, log_config=log_config)
        self._listener.start()
        self.active = self._listener.started
        if not self.active:
            # the reason (a busy port above all) belongs on the screen, not only in the log: a listener that is
            # silently absent is what the owner would otherwise see (Codex on 886)
            self.error = self._listener.error or msg("net.tls_listener_failed", port=self.port)
        return self.active

    def follow(self, data_dir, hosts) -> bool:
        """The router gave the PC another address while the program runs: a certificate for it, from the same authority,
        for the connections that begin from now on. Nothing is started again and no phone has to trust anything new.
        True when a certificate was made."""
        if not self.active or self.material is None or self._listener is None:
            return False
        if all(h in self.material.hosts for h in normalise_hosts(hosts) if _permitted_host(h)):
            return False
        try:
            self.material = prepare(data_dir, hosts)
            self._listener.server.config.ssl.load_cert_chain(str(self.material.cert), str(self.material.key))
        except (TlsError, OSError, ValueError) as e:      # what runs stays as it is, and the reason is in the log
            LOG.error("tls: the new address has no certificate yet: %s", e)
            return False
        return True

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
        self.active = False


class TlsListener:
    """The second port: uvicorn with the certificate, `lifespan="off"` so the program's start-up work (auto
    backup, daily checks, refusal flusher, search prewarm, stock integrity) runs once, not twice on the same
    database."""

    def __init__(self, app, material: Material, *, host: str = "0.0.0.0", port: int = DEFAULT_PORT,
                 log_config=None, wait_s: float = 15.0):
        self.app, self.material, self.host, self.port = app, material, host, port
        self.log_config, self.wait_s = log_config, wait_s
        self.server = None
        self.thread: threading.Thread | None = None
        self.started = False
        self.error: str | None = None

    def start(self) -> None:
        import uvicorn
        # the same PathOnly filter the main listener gets from uvicorn_log_config: a phone's search query never
        # reaches logs/server.log (#140). The dict config itself is applied once, by the main listener.
        from .accesslog import PathOnly
        logging.getLogger("uvicorn.access").addFilter(PathOnly())
        config = uvicorn.Config(self.app, host=self.host, port=self.port,
                                ssl_certfile=str(self.material.cert), ssl_keyfile=str(self.material.key),
                                lifespan="off", proxy_headers=False, server_header=False,
                                log_config=self.log_config)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True, name="tls-listener")
        self.thread.start()
        deadline = time.monotonic() + self.wait_s
        while time.monotonic() < deadline:
            if self.server.started:
                self.started = True
                LOG.info("tls: the shop network is served on https://%s:%s", self.host, self.bound_port)
                return
            if not self.thread.is_alive():
                break
            time.sleep(0.05)
        self.error = msg("net.tls_listener_failed", port=self.port)
        LOG.error("tls: %s", self.error)

    @property
    def bound_port(self) -> int | None:
        """The port actually bound (a test asks for 0 and reads the real one)."""
        try:
            return self.server.servers[0].sockets[0].getsockname()[1]
        except (AttributeError, IndexError, OSError):
            return self.port

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=5)


def shop_network(app, data_dir, hosts, *, port: int = DEFAULT_PORT, lan_host: str = "0.0.0.0",
                 log_config=None) -> tuple[str, MobileHttps]:
    """Open the shop-network listener, and say where the plain listener may bind.

    Returns (plain_host, mobile). On a TlsError the plain listener is handed back loopback only: the device keeps
    working, the shop network gets nothing at all (never plain http), and `mobile.error` carries the loud reason
    the screen shows."""
    mobile = MobileHttps(port=port)
    try:
        mobile.material = prepare(data_dir, hosts)
    except TlsError as e:
        mobile.error = str(e)
        LOG.error("tls: %s", e)
        return "127.0.0.1", mobile
    if not mobile.start(app, host=lan_host, log_config=log_config):
        mobile.error = mobile._listener.error if mobile._listener is not None else msg("net.tls_listener_failed",
                                                                                       port=port)
        return "127.0.0.1", mobile
    return lan_host, mobile
