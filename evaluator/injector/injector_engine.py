"""
evaluator/injector/injector_engine.py
=====================================
Orchestrates fault injection by delegating to the right method.
"""

import logging
from dataclasses import dataclass
from typing import Optional, Dict

from evaluator.generator.scenario_builder import FaultScenario
from evaluator.injector.mcp_injector import MCPInjector
from net_lab_mcp_server import eveng_send_commands

logger = logging.getLogger(__name__)

@dataclass
class InjectionResult:
    success: bool
    transcript: str
    before_state: Optional[Dict] = None

class InjectorEngine:
    def __init__(self):
        self.mcp_injector = MCPInjector()

    async def _get_before_state(self, lab_path: str, device: str, management_ip: Optional[str] = None) -> Dict:
        # Simplistic state capture for now: just grab show interfaces
        # A more advanced implementation would fetch routing tables, BGP neighbors, etc.
        if management_ip:
            logger.info(f"Using SSH to get before_state for {device} ({management_ip})")
            from mcp_servers import net_run_commands_on_device
            try:
                transcript = await net_run_commands_on_device(
                    device_management_ip=management_ip,
                    commands=["show ip interface brief"],
                    intention="State Capture",
                    confidence=1.0,
                    privileged=False,
                    model="cisco"
                )
                if not transcript.startswith("Error"):
                    return {"show_ip_interface_brief": transcript}
            except Exception as e:
                logger.warning(f"SSH capture failed: {e}. Falling back to console.")
                
        transcript = await eveng_send_commands(
            lab_path=lab_path,
            node_name=device,
            commands=["enable", "show ip interface brief"]
        )
        return {"show_ip_interface_brief": transcript}

    async def inject(self, scenario: FaultScenario) -> InjectionResult:
        """
        Inject a fault based on FaultScenario.
        """
        logger.info(f"InjectorEngine starting injection for scenario {scenario.scenario_id}")
        
        # 1. Record before_state
        before_state = await self._get_before_state(scenario.lab_path, scenario.device, scenario.management_ip)
        
        # 2. Inject
        transcript = await self.mcp_injector.inject(
            lab_path=scenario.lab_path,
            device=scenario.device,
            commands=scenario.injection_commands,
            device_type="cisco_ios", # Defaulting for now
            management_ip=scenario.management_ip
        )
        
        # In a real environment, we'd check the transcript for errors
        success = "Invalid input" not in transcript and "Error" not in transcript
        
        return InjectionResult(success=success, transcript=transcript, before_state=before_state)

    async def rollback(self, scenario: FaultScenario) -> InjectionResult:
        """
        Rollback a fault based on FaultScenario.
        """
        logger.info(f"InjectorEngine rolling back scenario {scenario.scenario_id}")
        
        transcript = await self.mcp_injector.rollback(
            lab_path=scenario.lab_path,
            device=scenario.device,
            commands=scenario.rollback_commands,
            device_type="cisco_ios", # Defaulting for now
            management_ip=scenario.management_ip
        )
        
        success = "Invalid input" not in transcript and "Error" not in transcript
        
        return InjectionResult(success=success, transcript=transcript)
