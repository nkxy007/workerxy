"""Bounded wrappers around Capinfos and TShark for untrusted capture files."""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
from pathlib import Path
from typing import Any, Iterable

PCAP_MAGIC = {bytes.fromhex(value) for value in ("a1b2c3d4", "d4c3b2a1", "a1b23c4d", "4d3cb2a1")}
PCAPNG_MAGIC = bytes.fromhex("0a0d0d0a")


def validate_capture_header(content: bytes, suffix: str) -> bool:
    header = bytes(content[:4])
    if suffix.lower() == ".pcap":
        return header in PCAP_MAGIC
    if suffix.lower() == ".pcapng":
        return header == PCAPNG_MAGIC
    return False


class PacketCaptureAnalyzer:
    STATISTICS_PROFILES = {
        "protocols": ["-q", "-z", "io,phs"], "ip_conversations": ["-q", "-z", "conv,ip"],
        "tcp_conversations": ["-q", "-z", "conv,tcp"], "udp_conversations": ["-q", "-z", "conv,udp"],
        "ip_endpoints": ["-q", "-z", "endpoints,ip"], "expert": ["-q", "-z", "expert"],
        "dns": ["-q", "-z", "dns,tree"], "sip": ["-q", "-z", "sip,stat"], "rtp": ["-q", "-z", "rtp,streams"],
    }
    SAFE_FIELDS = {
        "frame.number", "frame.time", "frame.time_relative", "frame.len", "frame.protocols", "eth.src", "eth.dst",
        "ip.src", "ip.dst", "ip.proto", "ipv6.src", "ipv6.dst", "tcp.srcport", "tcp.dstport", "tcp.stream", "tcp.flags",
        "tcp.analysis.retransmission", "tcp.analysis.fast_retransmission", "tcp.analysis.duplicate_ack",
        "tcp.analysis.zero_window", "tcp.analysis.window_full", "tcp.analysis.out_of_order",
        "tcp.analysis.lost_segment", "tcp.analysis.ack_rtt", "udp.srcport", "udp.dstport",
        "dns.qry.name", "dns.qry.type", "dns.flags.response", "dns.flags.rcode", "icmp.type", "icmp.code",
        "icmpv6.type", "arp.opcode", "arp.src.proto_ipv4", "arp.src.hw_mac", "dhcp.type", "dhcp.id",
        "dhcp.hw.mac_addr", "dhcp.option.dhcp", "dhcp.option.hostname", "dhcp.option.requested_ip_address",
        "dhcp.option.dhcp_server_id", "dhcp.option.ip_address_lease_time", "dhcp.option.subnet_mask",
        "dhcp.option.router", "dhcp.option.domain_name_server",
        "tls.handshake.type", "tls.handshake.extensions_server_name", "tls.record.version",
        "http.request.method", "http.host", "http.response.code", "vlan.id", "ospf.msg", "bgp.type",
        "bgp.notification.error_code", "sip.Method", "sip.Status-Code", "rtp.ssrc", "rtp.seq",
        "_ws.col.Protocol", "_ws.col.Info",
    }
    FIELD_ALIASES = {
        "_ws.col.protocol": "_ws.col.Protocol",
        "_ws.col.info": "_ws.col.Info",
        # Older Wireshark releases exposed DHCP under the BOOTP namespace.
        "bootp.type": "dhcp.type",
        "bootp.id": "dhcp.id",
        "bootp.hw.mac_addr": "dhcp.hw.mac_addr",
    }

    def __init__(self) -> None:
        self.tshark = self._resolve_binary("WORKERXY_TSHARK_PATH", "tshark")
        self.capinfos = self._resolve_binary("WORKERXY_CAPINFOS_PATH", "capinfos")
        self.timeout = max(1, int(os.getenv("WORKERXY_CAPTURE_TIMEOUT_SECONDS", "30")))
        self.max_output = max(4096, int(os.getenv("WORKERXY_CAPTURE_OUTPUT_MAX_BYTES", str(2 * 1024 * 1024))))
        self.packet_limit = max(1, int(os.getenv("WORKERXY_CAPTURE_PACKET_LIMIT", "200000")))

    @staticmethod
    def _resolve_binary(variable: str, default: str) -> str | None:
        configured = os.getenv(variable, default).strip()
        candidate = shutil.which(configured) if configured else None
        return str(Path(candidate).resolve()) if candidate else None

    def available(self) -> bool:
        return bool(self.tshark and self.capinfos)

    def _run(self, executable: str | None, args: list[str]) -> dict[str, Any]:
        if not executable:
            raise RuntimeError("Packet analysis is unavailable because the required Wireshark CLI is not installed")
        process = subprocess.Popen([executable, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   stdin=subprocess.DEVNULL, text=False, start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise RuntimeError(f"Packet analysis exceeded the {self.timeout}-second limit") from exc
        stdout, stderr = stdout or b"", stderr or b""
        result = {"output": stdout[:self.max_output].decode("utf-8", errors="replace"),
                  "truncated": len(stdout) > self.max_output,
                  "warnings": stderr[:min(self.max_output, 65536)].decode("utf-8", errors="replace").strip()}
        if process.returncode:
            raise RuntimeError((result["warnings"] or result["output"] or "Packet analyzer failed").strip())
        return result

    @staticmethod
    def identity(path: Path) -> dict[str, Any]:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return {"sha256": digest.hexdigest(), "size": path.stat().st_size}

    @staticmethod
    def _public_result(result: dict[str, Any], path: Path) -> dict[str, Any]:
        """Prevent a validated internal storage path from crossing the tool boundary."""
        private = str(path)
        return {
            **result,
            "output": str(result.get("output") or "").replace(private, path.name),
            "warnings": str(result.get("warnings") or "").replace(private, path.name),
        }

    def metadata(self, path: Path) -> dict[str, Any]:
        return {**self.identity(path), **self._public_result(self._run(self.capinfos, ["-Tm", str(path)]), path)}

    def statistics(self, path: Path, profile: str) -> dict[str, Any]:
        if profile not in self.STATISTICS_PROFILES:
            raise ValueError(f"Unsupported capture statistics profile: {profile}")
        args = ["-n", "-r", str(path), "-c", str(self.packet_limit), *self.STATISTICS_PROFILES[profile]]
        return {"profile": profile, **self._public_result(self._run(self.tshark, args), path)}

    def query(self, path: Path, display_filter: str, fields: Iterable[str], limit: int = 200) -> dict[str, Any]:
        display_filter = str(display_filter or "").strip()
        if not display_filter or len(display_filter) > 1000 or any(ord(char) < 32 for char in display_filter):
            raise ValueError("Display filter must contain 1 to 1000 printable characters")
        requested = list(dict.fromkeys(str(field).strip() for field in fields if str(field).strip()))
        if not requested:
            raise ValueError("At least one packet field is required")
        if len(requested) > 24:
            raise ValueError(f"At most 24 packet fields are allowed; received {len(requested)}")
        selected = list(dict.fromkeys(self.FIELD_ALIASES.get(field, field) for field in requested))
        rejected = [field for field in selected if field not in self.SAFE_FIELDS]
        if rejected:
            raise ValueError(f"Unsupported packet fields: {', '.join(rejected)}")
        limit = max(1, min(int(limit), 2000, self.packet_limit))
        args = ["-n", "-r", str(path), "-Y", display_filter, "-c", str(self.packet_limit), "-T", "fields", "-E", "header=y"]
        for field in selected:
            args.extend(["-e", field])
        result = self._public_result(self._run(self.tshark, args), path)
        lines = result["output"].splitlines()
        if lines:
            result["output"] = "\n".join(lines[: limit + 1]) + ("\n" if lines[: limit + 1] else "")
            result["truncated"] = bool(result["truncated"] or len(lines) > limit + 1)
        return {"display_filter": display_filter, "fields": selected, "limit": limit, **result}

    def packet_details(self, path: Path, frame_numbers: Iterable[int]) -> dict[str, Any]:
        numbers = sorted({int(number) for number in frame_numbers if 0 < int(number) <= self.packet_limit})
        if not numbers or len(numbers) > 20:
            raise ValueError("Provide between 1 and 20 valid frame numbers")
        display_filter = "frame.number in {" + ",".join(str(number) for number in numbers) + "}"
        fields = ["frame.number", "frame.time_relative", "frame.len", "_ws.col.Protocol", "ip.src", "ip.dst", "ipv6.src", "ipv6.dst", "tcp.srcport", "tcp.dstport", "udp.srcport", "udp.dstport", "_ws.col.Info"]
        result = self.query(path, display_filter, fields, len(numbers))
        return {"frame_numbers": numbers, **result}

    def baseline(self, path: Path) -> dict[str, Any]:
        return {"metadata": self.metadata(path), "profiles": {
            profile: self.statistics(path, profile) for profile in ("protocols", "ip_conversations", "expert")
        }}
