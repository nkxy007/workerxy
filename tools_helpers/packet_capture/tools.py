"""LangChain tools for the packet-capture specialist."""
import json
from pathlib import Path
from typing import Callable
from langchain_core.tools import tool
from .analyzer import PacketCaptureAnalyzer


def create_packet_capture_tools(resolver: Callable[[str], Path]):
    analyzer = PacketCaptureAnalyzer()

    @tool
    def capture_metadata(attachment_id: str) -> str:
        """Return bounded Capinfos metadata for an explicitly attached session capture."""
        return json.dumps(analyzer.metadata(resolver(attachment_id)), default=str)

    @tool
    def capture_statistics(attachment_id: str, profile: str) -> str:
        """Run a safe profile: protocols, ip_conversations, tcp_conversations, udp_conversations, ip_endpoints, expert, dns, sip, or rtp."""
        return json.dumps(analyzer.statistics(resolver(attachment_id), profile), default=str)

    @tool
    def capture_query(attachment_id: str, display_filter: str, fields: list[str], limit: int = 200) -> str:
        """Query an attached capture with a Wireshark display filter and safe metadata fields.

        Common fields include frame.number, frame.time_relative, frame.len, frame.protocols,
        eth.src, eth.dst, ip.src, ip.dst, udp.srcport, udp.dstport, tcp.srcport,
        tcp.dstport, _ws.col.Protocol, _ws.col.Info, dhcp.type, dhcp.id,
        dhcp.hw.mac_addr, dhcp.option.dhcp, dhcp.option.hostname,
        dhcp.option.requested_ip_address, and dhcp.option.dhcp_server_id.
        A rejected field returns a retryable JSON error containing the complete safe field list.
        """
        capture_path = resolver(attachment_id)
        try:
            return json.dumps(analyzer.query(capture_path, display_filter, fields, limit), default=str)
        except ValueError as exc:
            return json.dumps({
                "ok": False,
                "error": str(exc),
                "requested_fields": fields,
                "allowed_fields": sorted(analyzer.SAFE_FIELDS),
                "retryable": True,
            }, default=str)
        except RuntimeError as exc:
            # TShark validates display-filter syntax and field names only when
            # the command executes. Return those bounded failures to the agent
            # as a tool result so it can correct the query instead of aborting
            # the entire agent stream. Never expose the internal capture path.
            error = str(exc).replace(str(capture_path), capture_path.name)
            unavailable = not analyzer.tshark or error.startswith("Packet analysis is unavailable")
            timed_out = error.startswith("Packet analysis exceeded")
            return json.dumps({
                "ok": False,
                "error": error,
                "display_filter": display_filter,
                "requested_fields": fields,
                "retryable": not (unavailable or timed_out),
            }, default=str)

    @tool
    def capture_packet_details(attachment_id: str, frame_numbers: list[int]) -> str:
        """Return bounded protocol details for 1 to 20 selected frame numbers."""
        return json.dumps(analyzer.packet_details(resolver(attachment_id), frame_numbers), default=str)

    return [capture_metadata, capture_statistics, capture_query, capture_packet_details]
