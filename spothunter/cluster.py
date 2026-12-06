"""Send a spot to the DX cluster network (DX Spider / AR-Cluster / CC Cluster telnet nodes).
Spots posted on a well-connected node travel the worldwide cluster network and also appear on DX Summit."""

import logging
import re
import socket
import time

log = logging.getLogger(__name__)


class ClusterError(Exception):
    pass


def _read_until(sock, patterns, timeout):
    """Read until one of the regex patterns matches (case-insensitive). Returns all text read."""
    end = time.time() + timeout
    buf = ""
    while time.time() < end:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            continue
        if not chunk:
            break
        buf += chunk.decode("ascii", errors="replace")
        for p in patterns:
            if re.search(p, buf, re.IGNORECASE):
                return buf
    return buf


def send_spot(host, port, mycall, freq_khz, dxcall, comment="", timeout=20):
    """Log in with your callsign, post 'DX <freq> <call> <comment>', confirm it was accepted, log out."""
    mycall = mycall.upper().strip()
    dxcall = dxcall.upper().strip()
    freq = f"{float(freq_khz):.1f}"
    comment = re.sub(r"[^\x20-\x7e]", "", comment or "").strip()[:30]
    with socket.create_connection((host, int(port)), timeout=10) as s:
        s.settimeout(1.0)
        banner = _read_until(s, [r"login:", r"your call", r"call:\s*$", r"callsign"], timeout)
        if not re.search(r"login|call", banner, re.IGNORECASE):
            raise ClusterError("The cluster node didn't ask for a callsign.")
        s.sendall((mycall + "\r\n").encode("ascii"))
        # Wait for the command prompt; DX Spider prompts end with '>', AR-Cluster/CC with 'de <node>' lines
        welcome = _read_until(s, [r">\s*$", r"password", rf"{mycall}\s+de\s+\S+"], timeout)
        if re.search(r"password", welcome, re.IGNORECASE):
            s.sendall(b"\r\n")
            raise ClusterError("This node wants a password for your callsign. Choose another node in Settings > Spots.")
        time.sleep(0.5)
        s.sendall(f"DX {freq} {dxcall} {comment}\r\n".encode("ascii"))
        err_line = r"(?im)^(?!DX de).*(error|not allowed|invalid|sorry|duplicate).*$"
        reply = _read_until(s, [rf"DX de {re.escape(mycall)}", err_line], timeout)
        try:
            s.sendall(b"bye\r\n")
        except OSError:
            pass
    log.info("cluster reply: %s", reply.strip()[-300:])
    if re.search(rf"DX de {re.escape(mycall)}", reply, re.IGNORECASE):
        return True
    m = re.search(r"(?im)^(?!DX de)(.*(?:error|not allowed|invalid|sorry|duplicate).*)$", reply)
    raise ClusterError(m.group(1).strip() if m else "The node didn't confirm the spot.")
