import io
import struct
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from services.agent_service import AgentService
from tools_helpers.packet_capture import PacketCaptureAnalyzer, create_packet_capture_tools, validate_capture_header
from utils.file_handler import FileHandler
from utils.session_manager import SessionManager


def minimal_pcap() -> bytes:
    return struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)


def test_capture_headers_are_validated_independently_of_extension():
    assert validate_capture_header(minimal_pcap(), ".pcap")
    assert validate_capture_header(bytes.fromhex("0a0d0d0a") + b"rest", ".pcapng")
    assert not validate_capture_header(b"not a capture", ".pcap")
    assert not validate_capture_header(minimal_pcap(), ".pcapng")


def test_capture_storage_and_resolution_remain_inside_the_session(tmp_path):
    handler = FileHandler(str(tmp_path))
    success, error, path = handler.save_file(io.BytesIO(minimal_pcap()), "trace.pcap", "session-a", "capture")
    assert success and error is None

    service = object.__new__(AgentService)
    service.file_handler = handler
    service.session_manager = SessionManager()
    service.session_manager.create_session("session-a")
    service.session_manager.add_uploaded_file("session-a", "capture", handler.get_file_info(path))

    assert service._resolve_session_capture("session-a", path.name, {path.name}) == path.resolve()
    with pytest.raises(ValueError, match="explicitly attached"):
        service._resolve_session_capture("session-a", path.name, {"another.pcap"})
    with pytest.raises(ValueError, match="safe filename"):
        service._resolve_session_capture("session-a", "../trace.pcap", {"../trace.pcap"})


def test_capture_query_allowlists_fields_and_bounds_results(tmp_path):
    capture = tmp_path / "trace.pcap"
    capture.write_bytes(minimal_pcap())
    analyzer = PacketCaptureAnalyzer()
    analyzer.tshark = "/usr/bin/tshark"
    analyzer._run = MagicMock(return_value={"output": str(capture), "warnings": "", "truncated": False})

    result = analyzer.query(capture, "tcp.analysis.retransmission", ["frame.number", "ip.src"], 99999)
    assert result["limit"] == 2000
    assert str(capture) not in result["output"]
    assert "trace.pcap" in result["output"]
    args = analyzer._run.call_args.args[1]
    assert args[:4] == ["-n", "-r", str(capture), "-Y"]
    assert args[args.index("-c") + 1] == str(analyzer.packet_limit)
    with pytest.raises(ValueError, match="Unsupported packet fields: tcp.payload"):
        analyzer.query(capture, "tcp", ["tcp.payload"])


def test_capture_query_supports_skill_dhcp_fields_and_normalizes_aliases(tmp_path):
    capture = tmp_path / "dhcp.pcapng"
    capture.write_bytes(bytes.fromhex("0a0d0d0a") + b"placeholder")
    analyzer = PacketCaptureAnalyzer()
    analyzer._run = MagicMock(return_value={"output": "frame.number\tdhcp.type\t_ws.col.Info\n1\t1\tDiscover\n", "warnings": "", "truncated": False})

    result = analyzer.query(
        capture,
        "dhcp",
        ["frame.number", "dhcp.type", "dhcp.option.hostname", "dhcp.option.requested_ip_address", "_ws.col.info"],
    )

    assert result["fields"][-1] == "_ws.col.Info"
    args = analyzer._run.call_args.args[1]
    assert "dhcp.option.hostname" in args
    assert "dhcp.option.requested_ip_address" in args
    assert "_ws.col.Info" in args


def test_analyzer_never_invokes_a_shell(tmp_path):
    process = MagicMock()
    process.communicate.return_value = (b"ok", b"")
    process.returncode = 0
    analyzer = PacketCaptureAnalyzer()
    with patch("subprocess.Popen", return_value=process) as popen:
        analyzer._run("/usr/bin/tshark", ["-n", "-r", str(tmp_path / "capture.pcap")])
    command = popen.call_args.args[0]
    assert isinstance(command, list)
    assert popen.call_args.kwargs["start_new_session"] is True
    assert "shell" not in popen.call_args.kwargs


def test_packet_capture_tools_are_narrow_and_resolver_bound(tmp_path):
    capture = tmp_path / "trace.pcap"
    capture.write_bytes(minimal_pcap())
    tools = create_packet_capture_tools(lambda attachment_id: capture if attachment_id == "trace.pcap" else Path("missing"))
    assert [item.name for item in tools] == ["capture_metadata", "capture_statistics", "capture_query", "capture_packet_details"]


def test_capture_query_validation_error_is_retryable_for_the_agent(tmp_path):
    capture = tmp_path / "trace.pcap"
    capture.write_bytes(minimal_pcap())
    tools = create_packet_capture_tools(lambda _attachment_id: capture)
    result = __import__("json").loads(tools[2].invoke({
        "attachment_id": "trace.pcap",
        "display_filter": "dhcp",
        "fields": ["udp.payload"],
        "limit": 10,
    }))

    assert result["ok"] is False
    assert result["retryable"] is True
    assert "udp.payload" in result["error"]
    assert "dhcp.option.hostname" in result["allowed_fields"]


def test_capture_query_tshark_error_is_sanitized_and_retryable_for_the_agent(tmp_path):
    capture = tmp_path / "trace.pcap"
    capture.write_bytes(minimal_pcap())
    tools = create_packet_capture_tools(lambda _attachment_id: capture)

    with patch.object(
        PacketCaptureAnalyzer,
        "query",
        side_effect=RuntimeError(
            f'tshark: "udp.checksum_bad" is not a valid protocol or protocol field in {capture}'
        ),
    ):
        result = __import__("json").loads(tools[2].invoke({
            "attachment_id": "trace.pcap",
            "display_filter": "udp.checksum_bad",
            "fields": ["frame.number"],
            "limit": 10,
        }))

    assert result == {
        "ok": False,
        "error": 'tshark: "udp.checksum_bad" is not a valid protocol or protocol field in trace.pcap',
        "display_filter": "udp.checksum_bad",
        "requested_fields": ["frame.number"],
        "retryable": True,
    }


def test_packet_capture_subagent_exports_explicit_tshark_skill():
    from subagents import packet_capture_analyst
    assert packet_capture_analyst["name"] == "packet_capture_analyst"
    assert any(path.rstrip("/").endswith("skills/tshark") for path in packet_capture_analyst["skills"])
