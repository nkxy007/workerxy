"""
evaluator/generator/fault_library_db.py
=======================================
Database interactions for the FGS Fault Library.
The library stores LLM-generated and human-authored fault types that can be
reused across campaigns.
"""

import logging
import uuid
import json
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any
import aiosqlite

from evaluator.fgs_db import get_fgs_db

logger = logging.getLogger(__name__)

class FaultLibraryDB:
    def __init__(self):
        # We will retrieve the db path dynamically to avoid circular dependencies 
        # or early initialization issues.
        pass

    async def _get_db_path(self):
        fgs_db = await get_fgs_db()
        return fgs_db.db_path

    async def save_fault(self, fault_data: Dict[str, Any]) -> str:
        """Upsert a fault into the library. Returns fault_library_id."""
        db_path = await self._get_db_path()
        fault_id = fault_data.get('fault_library_id') or str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        
        async with aiosqlite.connect(db_path) as db:
            # Check if exists
            async with db.execute("SELECT 1 FROM fgs_fault_library WHERE fault_library_id = ?", (fault_id,)) as cursor:
                exists = await cursor.fetchone()

            if exists:
                await db.execute("""
                    UPDATE fgs_fault_library SET
                        fault_type = ?, device_role = ?, vendor = ?, description = ?,
                        expected_symptoms = ?, expected_root_cause = ?, expected_fix = ?,
                        inject_commands_template = ?, rollback_commands_template = ?,
                        difficulty_hint = ?, updated_at = ?
                    WHERE fault_library_id = ?
                """, (
                    fault_data.get('fault_type', ''),
                    fault_data.get('device_role'),
                    fault_data.get('vendor'),
                    fault_data.get('description'),
                    json.dumps(fault_data.get('expected_symptoms', [])),
                    json.dumps(fault_data.get('expected_root_cause', {})),
                    json.dumps(fault_data.get('expected_fix', [])),
                    fault_data.get('inject_commands_template'),
                    fault_data.get('rollback_commands_template'),
                    fault_data.get('difficulty_hint'),
                    now,
                    fault_id
                ))
            else:
                await db.execute("""
                    INSERT INTO fgs_fault_library (
                        fault_library_id, fault_type, device_role, vendor, description,
                        expected_symptoms, expected_root_cause, expected_fix,
                        inject_commands_template, rollback_commands_template,
                        difficulty_hint, source, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    fault_id,
                    fault_data.get('fault_type', ''),
                    fault_data.get('device_role'),
                    fault_data.get('vendor'),
                    fault_data.get('description'),
                    json.dumps(fault_data.get('expected_symptoms', [])),
                    json.dumps(fault_data.get('expected_root_cause', {})),
                    json.dumps(fault_data.get('expected_fix', [])),
                    fault_data.get('inject_commands_template'),
                    fault_data.get('rollback_commands_template'),
                    fault_data.get('difficulty_hint'),
                    fault_data.get('source', 'llm'),
                    fault_data.get('created_at', now)
                ))
            await db.commit()
        return fault_id

    async def get_all_faults(self, device_role: Optional[str] = None, vendor: Optional[str] = None) -> List[Dict[str, Any]]:
        """Query the library, optionally filtered."""
        db_path = await self._get_db_path()
        query = "SELECT * FROM fgs_fault_library WHERE 1=1"
        params = []
        if device_role:
            query += " AND device_role = ?"
            params.append(device_role)
        if vendor:
            query += " AND vendor = ?"
            params.append(vendor)
            
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(query, params) as cursor:
                rows = await cursor.fetchall()
                results = []
                for row in rows:
                    data = dict(row)
                    data['expected_symptoms'] = json.loads(data['expected_symptoms']) if data['expected_symptoms'] else []
                    data['expected_root_cause'] = json.loads(data['expected_root_cause']) if data['expected_root_cause'] else {}
                    data['expected_fix'] = json.loads(data['expected_fix']) if data['expected_fix'] else []
                    results.append(data)
                return results

    async def get_fault_by_id(self, fault_library_id: str) -> Optional[Dict[str, Any]]:
        """Return a single fault entry."""
        db_path = await self._get_db_path()
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM fgs_fault_library WHERE fault_library_id = ?", (fault_library_id,)) as cursor:
                row = await cursor.fetchone()
                if row:
                    data = dict(row)
                    data['expected_symptoms'] = json.loads(data['expected_symptoms']) if data['expected_symptoms'] else []
                    data['expected_root_cause'] = json.loads(data['expected_root_cause']) if data['expected_root_cause'] else {}
                    data['expected_fix'] = json.loads(data['expected_fix']) if data['expected_fix'] else []
                    return data
                return None

    async def add_manual_fault(self, entry: Dict[str, Any]) -> str:
        """Insert a human-authored fault with source='manual'."""
        entry['source'] = 'manual'
        return await self.save_fault(entry)
