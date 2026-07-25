"""
Session persistence management for WorkerXY.
"""

import json
import logging
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

logger = logging.getLogger("session_persistence")


class SessionPersistence:
    """Manages reading, writing, and listing chat session data on disk."""

    def __init__(self, base_dir: Optional[Path] = None):
        if base_dir is None:
            base_dir = Path.home() / ".net-deepagent" / "sessions"
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.base_dir, 0o700)
        except Exception:
            pass
        self.lock = threading.Lock()

    def _get_session_dir(self, session_id: str) -> Path:
        return self.base_dir / session_id

    def _validate_session_id(self, session_id: str) -> bool:
        if not session_id or not isinstance(session_id, str):
            return False
        # Disallow path traversal attempts
        if ".." in session_id or "/" in session_id or "\\" in session_id:
            return False
        return True

    def _generate_metadata(self, session_id: str, session_data: Dict[str, Any], owner: Optional[str] = None) -> Dict[str, Any]:
        title = "Untitled Session"
        messages = session_data.get("messages", [])
        if messages and isinstance(messages, list):
            for msg in messages:
                if isinstance(msg, dict) and msg.get("role") == "user":
                    content = msg.get("content", "")
                    if content:
                        title = content[:50] + "..." if len(content) > 50 else content
                        break

        if owner is None:
            try:
                from rbac import current_authz
                authz = current_authz.get()
                owner = authz.username if authz else os.environ.get("WORKERXY_USER", os.getlogin())
            except Exception:
                owner = "local_admin"

        now_str = datetime.now().isoformat()
        return {
            "session_id": session_id,
            "title": title,
            "owner": owner,
            "created_at": now_str,
            "last_activity": now_str,
            "message_count": len(messages),
            "version": "1.0"
        }

    def save_session(
        self,
        session_id: str,
        session_data: Dict[str, Any],
        metadata: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, Optional[str]]:
        if not self._validate_session_id(session_id):
            return False, "Invalid session ID"

        try:
            with self.lock:
                session_dir = self._get_session_dir(session_id)
                session_dir.mkdir(parents=True, exist_ok=True)

                session_file = session_dir / "session.json"
                with open(session_file, 'w', encoding='utf-8') as f:
                    json.dump(session_data, f, indent=2, ensure_ascii=False)

                if metadata is None:
                    metadata = self._generate_metadata(session_id, session_data)
                else:
                    metadata.setdefault('session_id', session_id)
                    metadata.setdefault('last_activity', datetime.now().isoformat())
                    metadata.setdefault('version', '1.0')
                    if 'owner' not in metadata:
                        try:
                            from rbac import current_authz
                            authz = current_authz.get()
                            metadata['owner'] = authz.username if authz else "local_admin"
                        except Exception:
                            metadata['owner'] = "local_admin"

                metadata_file = session_dir / "metadata.json"
                with open(metadata_file, 'w', encoding='utf-8') as f:
                    json.dump(metadata, f, indent=2, ensure_ascii=False)

                logger.info(f"Session {session_id} (owner: {metadata.get('owner')}) saved successfully")
                return True, None

        except Exception as e:
            error_msg = f"Error saving session {session_id}: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, error_msg

    def load_session(self, session_id: str) -> Tuple[bool, Optional[Dict], Optional[str]]:
        if not self._validate_session_id(session_id):
            return False, None, "Invalid session ID"

        try:
            session_dir = self._get_session_dir(session_id)
            session_file = session_dir / "session.json"
            if not session_file.exists():
                return False, None, f"Session file not found for {session_id}"

            with open(session_file, 'r', encoding='utf-8') as f:
                session_data = json.load(f)
            return True, session_data, None

        except Exception as e:
            error_msg = f"Error loading session {session_id}: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, None, error_msg

    def list_sessions(
        self,
        owner: Optional[str] = None,
        is_admin: bool = False,
        sort_by: str = "last_activity",
        reverse: bool = True,
        limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        sessions = []

        try:
            for session_dir in self.base_dir.iterdir():
                if not session_dir.is_dir():
                    continue

                metadata_file = session_dir / "metadata.json"
                if not metadata_file.exists():
                    session_file = session_dir / "session.json"
                    if session_file.exists():
                        try:
                            with open(session_file, 'r', encoding='utf-8') as f:
                                session_data = json.load(f)
                            metadata = self._generate_metadata(session_dir.name, session_data)
                            with open(metadata_file, 'w', encoding='utf-8') as f:
                                json.dump(metadata, f, indent=2, ensure_ascii=False)
                        except Exception as e:
                            logger.warning(f"Could not generate metadata for {session_dir.name}: {e}")
                            continue
                    else:
                        continue
                else:
                    try:
                        with open(metadata_file, 'r', encoding='utf-8') as f:
                            metadata = json.load(f)
                    except Exception as e:
                        logger.warning(f"Could not load metadata for {session_dir.name}: {e}")
                        continue

                # Filter by owner if specified and user is not admin
                if owner and not is_admin:
                    sess_owner = metadata.get("owner")
                    if sess_owner and sess_owner != owner:
                        continue

                sessions.append(metadata)

            if sort_by in ["last_activity", "created_at"]:
                sessions.sort(key=lambda x: x.get(sort_by, ""), reverse=reverse)
            elif sort_by == "title":
                sessions.sort(key=lambda x: x.get("title", "").lower(), reverse=reverse)

            if limit is not None and limit > 0:
                sessions = sessions[:limit]

            return sessions

        except Exception as e:
            logger.error(f"Error listing sessions: {e}", exc_info=True)
            return []
