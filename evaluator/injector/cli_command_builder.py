"""
evaluator/injector/cli_command_builder.py
=========================================
Generates concrete CLI commands based on fault_type and vendor.
"""

from typing import Dict, List, Tuple

CLI_COMMANDS: Dict[Tuple[str, str], Dict[str, List[str]]] = {
    # (fault_type, vendor) -> {"inject": [...], "rollback": [...]}
    ("interface_shutdown", "cisco_ios"): {
        "inject": ["interface {interface}", "shutdown"],
        "rollback": ["interface {interface}", "no shutdown"]
    },
    ("ospf_area_mismatch", "cisco_ios"): {
        "inject": ["router ospf 1", "network {network} {mask} area 99"],
        "rollback": ["router ospf 1", "no network {network} {mask} area 99",
                     "network {network} {mask} area 0"]
    },
    ("bgp_neighbor_shutdown", "cisco_ios"): {
        "inject": ["router bgp {asn}", "neighbor {neighbor} shutdown"],
        "rollback": ["router bgp {asn}", "no neighbor {neighbor} shutdown"]
    },
    # Add more as needed. The generator may also just provide explicit commands.
}

class CLICommandBuilder:
    @staticmethod
    def build_commands(fault_type: str, vendor: str, params: Dict[str, str]) -> Dict[str, List[str]]:
        """
        Builds injection and rollback commands by substituting parameters.
        Returns empty dict if no template found.
        """
        template = CLI_COMMANDS.get((fault_type, vendor))
        if not template:
            return {}
            
        return {
            "inject": [cmd.format(**params) for cmd in template["inject"]],
            "rollback": [cmd.format(**params) for cmd in template["rollback"]]
        }
