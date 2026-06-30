"""
evaluator/injector/mcp_injector.py
==================================
Uses existing net_lab_mcp_server tools to inject faults via EVE-NG console.
"""

import logging
from typing import List, Optional

from net_lab_mcp_server import eveng_send_commands
from mcp_servers import net_run_commands_on_device

logger = logging.getLogger(__name__)

class MCPInjector:
    async def inject(self, lab_path: str, device: str, commands: List[str], device_type: str, management_ip: Optional[str] = None) -> str:
        """
        Execute injection_commands via SSH if management IP exists, otherwise fallback to MCP console.
        """
        logger.info(f"Injecting fault on {device} in {lab_path} (mgmt_ip={management_ip})")
        
        # If we have an IP, attempt SSH first
        if management_ip:
            logger.info(f"Using SSH for injection on {management_ip}")
            try:
                transcript = await net_run_commands_on_device(
                    device_management_ip=management_ip,
                    commands=commands,
                    intention="Fault Injection",
                    confidence=1.0,
                    privileged=True,
                    model="cisco" if device_type.startswith("cisco") else device_type
                )
                if not transcript.startswith("Error"):
                    return transcript
                logger.warning(f"SSH injection failed on {management_ip}: {transcript}. Falling back to console.")
            except Exception as e:
                logger.warning(f"SSH injection exception on {management_ip}: {e}. Falling back to console.")

        # Fallback to EVE-NG console
        logger.info(f"Using EVE-NG console for injection on {device}")
        if device_type.startswith("cisco"):
            full_commands = ["enable", "configure terminal"] + commands + ["end"]
        else:
            full_commands = commands
            
        transcript = await eveng_send_commands(
            lab_path=lab_path,
            node_name=device,
            commands=full_commands
        )
        return transcript

    async def rollback(self, lab_path: str, device: str, commands: List[str], device_type: str, management_ip: Optional[str] = None) -> str:
        """
        Execute rollback_commands via SSH if management IP exists, otherwise fallback to MCP console.
        """
        logger.info(f"Rolling back fault on {device} in {lab_path} (mgmt_ip={management_ip})")
        
        # If we have an IP, attempt SSH first
        if management_ip:
            logger.info(f"Using SSH for rollback on {management_ip}")
            try:
                transcript = await net_run_commands_on_device(
                    device_management_ip=management_ip,
                    commands=commands,
                    intention="Fault Rollback",
                    confidence=1.0,
                    privileged=True,
                    model="cisco" if device_type.startswith("cisco") else device_type
                )
                if not transcript.startswith("Error"):
                    return transcript
                logger.warning(f"SSH rollback failed on {management_ip}: {transcript}. Falling back to console.")
            except Exception as e:
                logger.warning(f"SSH rollback exception on {management_ip}: {e}. Falling back to console.")

        # Fallback to EVE-NG console
        logger.info(f"Using EVE-NG console for rollback on {device}")
        if device_type.startswith("cisco"):
            full_commands = ["enable", "configure terminal"] + commands + ["end"]
        else:
            full_commands = commands
            
        transcript = await eveng_send_commands(
            lab_path=lab_path,
            node_name=device,
            commands=full_commands
        )
        return transcript
