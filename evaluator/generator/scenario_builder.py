"""
evaluator/generator/scenario_builder.py
=======================================
Dataclasses for representing a FaultScenario.
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional

@dataclass
class FaultScenario:
    scenario_id: str
    fault_id: str
    device: str
    fault_type: str
    severity: str
    difficulty: int
    expected_symptoms: List[str]
    expected_root_cause: Dict[str, str]
    expected_fix: List[str]
    ground_truth_yaml: str
    injection_intent: str
    rollback_intent: str
    noc_task_prompt: str
    injection_commands: Optional[List[str]] = None
    rollback_commands: Optional[List[str]] = None
    campaign_id: Optional[str] = None
    lab_path: Optional[str] = None
    fault_library_id: Optional[str] = None
    management_ip: Optional[str] = None

    @classmethod
    def from_dict(cls, value: Dict) -> "FaultScenario":
        """Rehydrate a persisted scenario while accepting the DB field aliases."""
        return cls(
            scenario_id=value.get("scenario_id", ""),
            fault_id=value.get("fault_id", ""),
            device=value.get("device", ""),
            fault_type=value.get("fault_type", ""),
            severity=value.get("severity", "medium"),
            difficulty=int(value.get("difficulty") or 1),
            expected_symptoms=value.get("expected_symptoms") or value.get("expected_symptom") or [],
            expected_root_cause=value.get("expected_root_cause") or {},
            expected_fix=value.get("expected_fix") or [],
            ground_truth_yaml=value.get("ground_truth_yaml") or value.get("ground_truth") or "",
            injection_intent=value.get("injection_intent") or "",
            rollback_intent=value.get("rollback_intent") or "",
            noc_task_prompt=value.get("noc_task_prompt") or "Investigate and restore the network fault.",
            injection_commands=value.get("injection_commands"),
            rollback_commands=value.get("rollback_commands"),
            campaign_id=value.get("campaign_id"),
            lab_path=value.get("lab_path"),
            fault_library_id=value.get("fault_library_id"),
            management_ip=value.get("management_ip"),
        )

    def to_dict(self) -> Dict:
        return {
            "scenario_id": self.scenario_id,
            "campaign_id": self.campaign_id,
            "lab_path": self.lab_path,
            "fault_id": self.fault_id,
            "device": self.device,
            "fault_type": self.fault_type,
            "severity": self.severity,
            "difficulty": self.difficulty,
            "fault_library_id": self.fault_library_id,
            "expected_symptoms": self.expected_symptoms,
            "expected_root_cause": self.expected_root_cause,
            "expected_fix": self.expected_fix,
            "ground_truth_yaml": self.ground_truth_yaml,
            "injection_intent": self.injection_intent,
            "rollback_intent": self.rollback_intent,
            "injection_commands": self.injection_commands,
            "rollback_commands": self.rollback_commands,
            "noc_task_prompt": self.noc_task_prompt,
        }
