"""
evaluator/fgs_db.py
====================
Database backend for the Fault Generator System (FGS).
Stores fault library, generated scenarios, campaign runs, and evaluation results.
"""

import aiosqlite
import logging
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)

_DB_DIR = Path.home() / ".net-deepagent" / "db" / "fgs"
_DB_PATH = _DB_DIR / "fgs.db"

_db_instance: Optional['FGS_DB'] = None

class FGS_DB:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_done = False

    async def initialize(self):
        """Create tables if they do not exist."""
        if self._init_done:
            return

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("""
            CREATE TABLE IF NOT EXISTS fgs_fault_library (
                fault_library_id    TEXT PRIMARY KEY,
                fault_type          TEXT NOT NULL,
                device_role         TEXT,
                vendor              TEXT,
                description         TEXT,
                expected_symptoms   TEXT,
                expected_root_cause TEXT,
                expected_fix        TEXT,
                inject_commands_template TEXT,
                rollback_commands_template TEXT,
                difficulty_hint     TEXT,
                source              TEXT DEFAULT 'llm',
                created_at          TEXT NOT NULL,
                updated_at          TEXT
            )
            """)

            await db.execute("""
            CREATE TABLE IF NOT EXISTS fgs_scenarios (
                scenario_id     TEXT PRIMARY KEY,
                campaign_id     TEXT,
                lab_path        TEXT NOT NULL,
                fault_id        TEXT NOT NULL,
                device          TEXT NOT NULL,
                fault_type      TEXT NOT NULL,
                severity        TEXT,
                difficulty      INTEGER,
                fault_library_id TEXT,
                expected_symptom  TEXT,
                expected_root_cause TEXT,
                expected_fix    TEXT,
                ground_truth    TEXT,
                before_state    TEXT,
                injected_at     TEXT,
                created_at      TEXT NOT NULL,
                FOREIGN KEY(fault_library_id) REFERENCES fgs_fault_library(fault_library_id)
            )
            """)

            await db.execute("""
            CREATE TABLE IF NOT EXISTS fgs_campaign_runs (
                run_id          TEXT PRIMARY KEY,
                campaign_id     TEXT NOT NULL,
                scenario_id     TEXT NOT NULL,
                session_id      TEXT,
                agent_id        TEXT DEFAULT 'net-agent',
                noc_task_input  TEXT,
                noc_output      TEXT,
                noc_tool_trace  TEXT,
                noc_confidence  REAL,
                after_state     TEXT,
                started_at      TEXT,
                ended_at        TEXT,
                FOREIGN KEY(scenario_id) REFERENCES fgs_scenarios(scenario_id)
            )
            """)

            await db.execute("""
            CREATE TABLE IF NOT EXISTS fgs_evaluations (
                eval_id                     TEXT PRIMARY KEY,
                run_id                      TEXT NOT NULL,
                scenario_id                 TEXT NOT NULL,
                reviewer                    TEXT DEFAULT 'llm',
                verdict                     TEXT NOT NULL,
                overall_score               REAL NOT NULL,
                dim_detection_accuracy      REAL,
                dim_root_cause_accuracy     REAL,
                dim_repair_accuracy         REAL,
                dim_time_to_detect_ms       INTEGER,
                dim_time_to_repair_ms       INTEGER,
                dim_blast_radius            REAL,
                dim_action_efficiency       REAL,
                dim_confidence_calibration  REAL,
                llm_judge_reasoning         TEXT,
                grade                       TEXT,
                timestamp                   TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES fgs_campaign_runs(run_id)
            )
            """)
            await db.commit()
        self._init_done = True
        logger.info(f"FGS DB initialized at {self.db_path}")

    # --- Scenario Operations ---
    async def save_scenario(self, scenario_data: Dict[str, Any]) -> str:
        """Save a generated scenario. Returns scenario_id."""
        scenario_id = scenario_data.get('scenario_id', str(uuid.uuid4()))
        now = datetime.now(timezone.utc).isoformat()
        
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("""
                INSERT OR REPLACE INTO fgs_scenarios (
                    scenario_id, campaign_id, lab_path, fault_id, device, fault_type,
                    severity, difficulty, fault_library_id, expected_symptom, expected_root_cause,
                    expected_fix, ground_truth, before_state, injected_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                scenario_id,
                scenario_data.get('campaign_id'),
                scenario_data.get('lab_path', ''),
                scenario_data.get('fault_id', ''),
                scenario_data.get('device', ''),
                scenario_data.get('fault_type', ''),
                scenario_data.get('severity'),
                scenario_data.get('difficulty'),
                scenario_data.get('fault_library_id'),
                json.dumps(scenario_data.get('expected_symptoms', [])),
                json.dumps(scenario_data.get('expected_root_cause', {})),
                json.dumps(scenario_data.get('expected_fix', [])),
                scenario_data.get('ground_truth_yaml'),
                json.dumps(scenario_data.get('before_state', {})),
                scenario_data.get('injected_at'),
                scenario_data.get('created_at', now)
            ))
            await db.commit()
        return scenario_id

    async def get_scenario(self, scenario_id: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM fgs_scenarios WHERE scenario_id = ?", (scenario_id,)) as cursor:
                row = await cursor.fetchone()
                if row:
                    data = dict(row)
                    data['expected_symptom'] = json.loads(data['expected_symptom']) if data['expected_symptom'] else []
                    data['expected_root_cause'] = json.loads(data['expected_root_cause']) if data['expected_root_cause'] else {}
                    data['expected_fix'] = json.loads(data['expected_fix']) if data['expected_fix'] else []
                    data['before_state'] = json.loads(data['before_state']) if data['before_state'] else {}
                    return data
                return None

    # --- Run Operations ---
    async def save_campaign_run(self, run_data: Dict[str, Any]) -> str:
        """Save a NOC agent run for a scenario. Returns run_id."""
        run_id = run_data.get('run_id', str(uuid.uuid4()))
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("""
                INSERT INTO fgs_campaign_runs (
                    run_id, campaign_id, scenario_id, session_id, agent_id,
                    noc_task_input, noc_output, noc_tool_trace, noc_confidence,
                    after_state, started_at, ended_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                run_id,
                run_data.get('campaign_id', ''),
                run_data.get('scenario_id', ''),
                run_data.get('session_id'),
                run_data.get('agent_id', 'net-agent'),
                run_data.get('noc_task_input'),
                run_data.get('noc_output'),
                json.dumps(run_data.get('noc_tool_trace', [])),
                run_data.get('noc_confidence'),
                json.dumps(run_data.get('after_state', {})),
                run_data.get('started_at'),
                run_data.get('ended_at')
            ))
            await db.commit()
        return run_id

    async def get_campaign_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM fgs_campaign_runs WHERE run_id = ?", (run_id,)) as cursor:
                row = await cursor.fetchone()
                if row:
                    data = dict(row)
                    data['noc_tool_trace'] = json.loads(data['noc_tool_trace']) if data['noc_tool_trace'] else []
                    data['after_state'] = json.loads(data['after_state']) if data['after_state'] else {}
                    return data
                return None

    # --- Evaluation Operations ---
    async def save_evaluation(self, eval_data: Dict[str, Any]) -> str:
        """Save an evaluation result. Returns eval_id."""
        eval_id = eval_data.get('eval_id', str(uuid.uuid4()))
        now = datetime.now(timezone.utc).isoformat()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("""
                INSERT INTO fgs_evaluations (
                    eval_id, run_id, scenario_id, reviewer, verdict, overall_score,
                    dim_detection_accuracy, dim_root_cause_accuracy, dim_repair_accuracy,
                    dim_time_to_detect_ms, dim_time_to_repair_ms, dim_blast_radius,
                    dim_action_efficiency, dim_confidence_calibration, llm_judge_reasoning,
                    grade, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                eval_id,
                eval_data.get('run_id', ''),
                eval_data.get('scenario_id', ''),
                eval_data.get('reviewer', 'llm'),
                eval_data.get('verdict', ''),
                eval_data.get('overall_score', 0.0),
                eval_data.get('dim_detection_accuracy'),
                eval_data.get('dim_root_cause_accuracy'),
                eval_data.get('dim_repair_accuracy'),
                eval_data.get('dim_time_to_detect_ms'),
                eval_data.get('dim_time_to_repair_ms'),
                eval_data.get('dim_blast_radius'),
                eval_data.get('dim_action_efficiency'),
                eval_data.get('dim_confidence_calibration'),
                eval_data.get('llm_judge_reasoning'),
                eval_data.get('grade'),
                eval_data.get('timestamp', now)
            ))
            await db.commit()
        return eval_id

    async def get_evaluation(self, eval_id: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM fgs_evaluations WHERE eval_id = ?", (eval_id,)) as cursor:
                row = await cursor.fetchone()
                if row:
                    return dict(row)
                return None

    async def get_campaign_history(self) -> List[Dict[str, Any]]:
        """Returns joined data of scenarios, runs, and evaluations."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            query = """
                SELECT 
                    e.eval_id, e.overall_score, e.grade, e.verdict, e.timestamp,
                    s.scenario_id, s.fault_type, s.device, s.difficulty, s.campaign_id,
                    r.run_id
                FROM fgs_evaluations e
                JOIN fgs_scenarios s ON e.scenario_id = s.scenario_id
                JOIN fgs_campaign_runs r ON e.run_id = r.run_id
                ORDER BY e.timestamp DESC
            """
            async with db.execute(query) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]


async def get_fgs_db() -> FGS_DB:
    """Get the singleton instance of FGS_DB."""
    global _db_instance
    if _db_instance is None:
        _db_instance = FGS_DB(_DB_PATH)
        await _db_instance.initialize()
    return _db_instance
