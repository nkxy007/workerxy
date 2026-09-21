"""
Session persistence utility for saving and loading sessions to/from disk.
Handles session serialization, storage, and retrieval.
"""

import json
import shutil
import logging
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime
import threading
import os

logger = logging.getLogger(__name__)


class SessionPersistence:
    """Manages session persistence to disk."""

    def __init__(self, base_dir: str = "~/.net_deepagent/sessions"):
        """
        Initialize SessionPersistence.

        Args:
            base_dir: Base directory for session storage
        """
        self.base_dir = Path(base_dir).expanduser()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        logger.info(f"SessionPersistence initialized with base_dir: {self.base_dir}")

    def _get_session_dir(self, session_id: str) -> Path:
        """
        Get directory path for a session.

        Args:
            session_id: Session identifier

        Returns:
            Path to session directory
        """
        return self.base_dir / session_id

    def _validate_session_id(self, session_id: str) -> bool:
        """
        Validate session ID format.

        Args:
            session_id: Session identifier to validate

        Returns:
            True if valid
        """
        # Basic validation - should be a valid UUID or safe string
        if not session_id or len(session_id) > 100:
            return False
        # Check for path traversal attempts
        if ".." in session_id or "/" in session_id or "\\" in session_id:
            return False
        return True

    def save_session(
        self,
        session_id: str,
        session_data: Dict[str, Any],
        metadata: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, Optional[str]]:
        """
        Save session to disk.

        Args:
            session_id: Session identifier
            session_data: Complete session data dictionary
            metadata: Optional metadata (title, preview, tags, etc.)

        Returns:
            Tuple of (success, error_message)
        """
        if not self._validate_session_id(session_id):
            return False, "Invalid session ID"

        try:
            with self.lock:
                session_dir = self._get_session_dir(session_id)
                session_dir.mkdir(parents=True, exist_ok=True)

                # Save session data
                session_file = session_dir / "session.json"
                with open(session_file, 'w', encoding='utf-8') as f:
                    json.dump(session_data, f, indent=2, ensure_ascii=False)

                # Generate or update metadata
                if metadata is None:
                    metadata = self._generate_metadata(session_id, session_data)
                    # Owner attribution is an authorization boundary, not
                    # disposable display metadata. Autosave often runs outside
                    # the originating HTTP/Streamlit identity context, so keep
                    # the canonical owner already persisted for this session.
                    metadata_file = session_dir / "metadata.json"
                    if metadata_file.exists():
                        try:
                            with open(metadata_file, 'r', encoding='utf-8') as f:
                                existing_metadata = json.load(f)
                            existing_owner = existing_metadata.get('owner')
                            if isinstance(existing_owner, str) and existing_owner.strip():
                                metadata['owner'] = existing_owner.strip()
                        except (OSError, json.JSONDecodeError, AttributeError):
                            logger.warning(
                                "Could not preserve existing owner metadata for session %s",
                                session_id,
                            )
                else:
                    # Ensure required fields are present
                    metadata.setdefault('session_id', session_id)
                    metadata.setdefault('last_activity', datetime.now().isoformat())
                    metadata.setdefault('version', '1.0')
                    if 'owner' not in metadata:
                        metadata['owner'] = self._resolve_current_owner()

                # Save metadata
                metadata_file = session_dir / "metadata.json"
                with open(metadata_file, 'w', encoding='utf-8') as f:
                    json.dump(metadata, f, indent=2, ensure_ascii=False)

                logger.info(f"Session {session_id} saved successfully")
                return True, None

        except Exception as e:
            error_msg = f"Error saving session {session_id}: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, error_msg

    def load_session(self, session_id: str) -> Tuple[bool, Optional[Dict], Optional[str]]:
        """
        Load session from disk.

        Args:
            session_id: Session identifier

        Returns:
            Tuple of (success, session_data, error_message)
        """
        if not self._validate_session_id(session_id):
            return False, None, "Invalid session ID"

        try:
            session_dir = self._get_session_dir(session_id)
            session_file = session_dir / "session.json"

            if not session_file.exists():
                return False, None, f"Session {session_id} not found"

            with open(session_file, 'r', encoding='utf-8') as f:
                session_data = json.load(f)

            # Merge metadata from metadata.json into session_data
            meta = self.get_metadata(session_id)
            if meta:
                session_data.setdefault('metadata', {}).update(meta)

            logger.info(f"Session {session_id} loaded successfully")
            return True, session_data, None

        except json.JSONDecodeError as e:
            error_msg = f"Corrupted session file for {session_id}: {str(e)}"
            logger.error(error_msg)
            return False, None, error_msg
        except Exception as e:
            error_msg = f"Error loading session {session_id}: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, None, error_msg

    def list_sessions(
        self,
        owner: Optional[str] = None,
        is_admin: bool = False,
        sort_by: str = 'last_activity',
        reverse: bool = True,
        limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """
        List all saved sessions with metadata.

        Args:
            owner: Optional username filter
            is_admin: If True, bypasses owner filter
            sort_by: Field to sort by ('last_activity', 'created_at', 'title')
            reverse: Sort in reverse order (newest first)
            limit: Optional limit on number of sessions to return

        Returns:
            List of session metadata dictionaries
        """
        sessions = []

        try:
            for session_dir in self.base_dir.iterdir():
                if not session_dir.is_dir():
                    continue

                metadata_file = session_dir / "metadata.json"
                if not metadata_file.exists():
                    # Try to generate metadata from session file
                    session_file = session_dir / "session.json"
                    if session_file.exists():
                        try:
                            with open(session_file, 'r', encoding='utf-8') as f:
                                session_data = json.load(f)
                            metadata = self._generate_metadata(session_dir.name, session_data)
                            # Save generated metadata
                            with open(metadata_file, 'w', encoding='utf-8') as f:
                                json.dump(metadata, f, indent=2, ensure_ascii=False)
                        except Exception as e:
                            logger.warning(f"Could not generate metadata for {session_dir.name}: {e}")
                            continue
                    else:
                        continue

                try:
                    with open(metadata_file, 'r', encoding='utf-8') as f:
                        metadata = json.load(f)

                    # Filter by owner if specified and user is not admin
                    if owner and not is_admin:
                        sess_owner = metadata.get("owner")
                        if sess_owner != owner:
                            continue

                    sessions.append(metadata)
                except Exception as e:
                    logger.warning(f"Could not load metadata for {session_dir.name}: {e}")
                    continue

            # Sort sessions
            if sort_by in ['last_activity', 'created_at']:
                sessions.sort(
                    key=lambda x: x.get(sort_by, ''),
                    reverse=reverse
                )
            elif sort_by == 'title':
                sessions.sort(
                    key=lambda x: x.get('title', '').lower(),
                    reverse=reverse
                )

            # Apply limit
            if limit:
                sessions = sessions[:limit]

            return sessions

        except Exception as e:
            logger.error(f"Error listing sessions: {e}", exc_info=True)
            return []

    def search_sessions(
        self,
        query: str,
        limit: int = 5,
        owner: Optional[str] = None,
        is_admin: bool = False,
    ) -> str:
        """
        Search sessions for a keyword or phrase.
        
        Args:
            query: The search string.
            limit: Maximum number of results to return.
            
        Returns:
            A formatted string containing the search results.
        """
        results = []
        query_lower = query.lower()
        keywords = query_lower.split()

        try:
            for session_dir in self.base_dir.iterdir():
                if not session_dir.is_dir():
                    continue

                session_file = session_dir / "session.json"
                metadata_file = session_dir / "metadata.json"
                
                if not session_file.exists():
                    continue
                    
                try:
                    with open(session_file, 'r', encoding='utf-8') as f:
                        session_data = json.load(f)
                        
                    metadata = {}
                    if metadata_file.exists():
                        with open(metadata_file, 'r', encoding='utf-8') as f:
                            metadata = json.load(f)
                    if owner and not is_admin and metadata.get("owner") != owner:
                        continue
                            
                    # Combine all text for searching
                    messages = session_data.get('messages', [])
                    all_text = " ".join([m.get('content', '') for m in messages]).lower()
                    title = metadata.get('title', '').lower()
                    
                    # Simple scoring based on term frequency
                    score = 0
                    # Exact phrase match gets high score
                    if query_lower in all_text or query_lower in title:
                        score += 10
                        
                    # Keyword matches
                    for kw in keywords:
                        if len(kw) < 3:
                            continue
                        if kw in title:
                            score += 3
                        if kw in all_text:
                            score += 1
                            
                    if score > 0:
                        # Extract a snippet
                        snippet = ""
                        for msg in messages:
                            content = msg.get('content', '')
                            if any(kw in content.lower() for kw in keywords if len(kw) >= 3):
                                # Get a context window
                                idx = content.lower().find(keywords[0] if len(keywords[0])>=3 else query_lower)
                                if idx == -1: idx = 0
                                start = max(0, idx - 40)
                                end = min(len(content), idx + 80)
                                snippet = f"...{content[start:end]}..."
                                break
                                
                        if not snippet:
                            snippet = metadata.get('preview', '')
                            
                        results.append({
                            'session_id': session_dir.name,
                            'title': metadata.get('title', 'Untitled'),
                            'date': metadata.get('last_activity', '')[:10],
                            'score': score,
                            'snippet': snippet
                        })
                        
                except Exception as e:
                    logger.warning(f"Error searching session {session_dir.name}: {e}")
                    
            # Sort by score descending
            results.sort(key=lambda x: x['score'], reverse=True)
            
            if not results:
                return "No matching sessions found."
                
            formatted_results = []
            for i, r in enumerate(results[:limit]):
                formatted_results.append(
                    f"{i+1}. Session: {r['title']} (Date: {r['date']})\n"
                    f"   Context: {r['snippet'].strip()}"
                )
                
            return "\n\n".join(formatted_results)
            
        except Exception as e:
            logger.error(f"Error during search: {e}", exc_info=True)
            return f"Error occurred during search: {str(e)}"

    def delete_session(self, session_id: str) -> Tuple[bool, Optional[str]]:
        """
        Delete a saved session.

        Args:
            session_id: Session identifier

        Returns:
            Tuple of (success, error_message)
        """
        if not self._validate_session_id(session_id):
            return False, "Invalid session ID"

        try:
            with self.lock:
                session_dir = self._get_session_dir(session_id)

                if not session_dir.exists():
                    return False, f"Session {session_id} not found"

                shutil.rmtree(session_dir)
                logger.info(f"Session {session_id} deleted successfully")
                return True, None

        except Exception as e:
            error_msg = f"Error deleting session {session_id}: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, error_msg

    def session_exists(self, session_id: str) -> bool:
        """
        Check if a session exists on disk.

        Args:
            session_id: Session identifier

        Returns:
            True if session exists
        """
        if not self._validate_session_id(session_id):
            return False

        session_dir = self._get_session_dir(session_id)
        session_file = session_dir / "session.json"
        return session_file.exists()

    def get_metadata(self, session_id: str) -> Optional[Dict[str, Any]]:
        """
        Get metadata for a session.

        Args:
            session_id: Session identifier

        Returns:
            Metadata dictionary or None if not found
        """
        if not self._validate_session_id(session_id):
            return None

        try:
            session_dir = self._get_session_dir(session_id)
            metadata_file = session_dir / "metadata.json"

            if not metadata_file.exists():
                return None

            with open(metadata_file, 'r', encoding='utf-8') as f:
                return json.load(f)

        except Exception as e:
            logger.error(f"Error loading metadata for {session_id}: {e}")
            return None

    def update_metadata(
        self,
        session_id: str,
        metadata_updates: Dict[str, Any]
    ) -> Tuple[bool, Optional[str]]:
        """
        Update session metadata.

        Args:
            session_id: Session identifier
            metadata_updates: Dictionary of metadata fields to update

        Returns:
            Tuple of (success, error_message)
        """
        if not self._validate_session_id(session_id):
            return False, "Invalid session ID"

        try:
            with self.lock:
                session_dir = self._get_session_dir(session_id)
                metadata_file = session_dir / "metadata.json"

                # Load existing metadata
                if metadata_file.exists():
                    with open(metadata_file, 'r', encoding='utf-8') as f:
                        metadata = json.load(f)
                else:
                    metadata = {'session_id': session_id, 'version': '1.0'}

                # Update fields
                metadata.update(metadata_updates)
                metadata['last_activity'] = datetime.now().isoformat()

                # Save updated metadata
                with open(metadata_file, 'w', encoding='utf-8') as f:
                    json.dump(metadata, f, indent=2, ensure_ascii=False)

                logger.info(f"Metadata updated for session {session_id}")
                return True, None

        except Exception as e:
            error_msg = f"Error updating metadata for {session_id}: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, error_msg

    def _resolve_current_owner(self) -> str:
        owner = None
        try:
            from rbac import current_authz
            authz = current_authz.get()
            if authz and authz.username:
                owner = authz.username
        except Exception:
            pass

        if not owner:
            try:
                import sys
                if "streamlit" in sys.modules:
                    import streamlit as st
                    if getattr(st, "session_state", None):
                        if st.session_state.get("username"):
                            owner = st.session_state["username"]
                        elif st.session_state.get("authz"):
                            owner = st.session_state["authz"].username
            except Exception:
                pass

        if not owner:
            try:
                owner = os.environ.get("WORKERXY_USER", os.getlogin())
            except Exception:
                owner = "local_admin"

        return owner

    def _generate_metadata(
        self,
        session_id: str,
        session_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Generate metadata from session data.

        Args:
            session_id: Session identifier
            session_data: Session data dictionary

        Returns:
            Metadata dictionary
        """
        messages = session_data.get('messages', [])
        artifacts = session_data.get('artifacts', [])
        uploaded_files = session_data.get('uploaded_files', {})

        # Generate title from first user message
        title = "Untitled Session"
        preview = ""
        if messages:
            first_user_msg = next(
                (msg for msg in messages if msg.get('role') == 'user'),
                None
            )
            if first_user_msg:
                content = first_user_msg.get('content', '')
                # Use first 50 chars as title
                title = content[:50].strip()
                if len(content) > 50:
                    title += "..."
                # Use first 150 chars as preview
                preview = content[:150].strip()
                if len(content) > 150:
                    preview += "..."

        # Count files
        file_count = (
            len(uploaded_files.get('documents', [])) +
            len(uploaded_files.get('diagrams', []))
        )

        owner = self._resolve_current_owner()

        token_usage = session_data.get('token_usage', {})
        if not token_usage and 'tokens' in session_data:
            token_usage = session_data.get('tokens', {})

        return {
            'session_id': session_id,
            'title': title,
            'preview': preview,
            'owner': owner,
            'created_at': session_data.get('created_at', datetime.now().isoformat()),
            'last_activity': session_data.get('last_activity', datetime.now().isoformat()),
            'message_count': len(messages),
            'artifact_count': len(artifacts),
            'file_count': file_count,
            'token_usage': token_usage,
            'version': '1.0'
        }

    def record_token_usage(
        self,
        session_id: str,
        model: str,
        agent_name: str = "main_agent",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> Tuple[bool, Optional[str]]:
        """Record/accumulate token usage and cost for a session in metadata."""
        if not self._validate_session_id(session_id):
            return False, "Invalid session ID"
        try:
            with self.lock:
                session_dir = self._get_session_dir(session_id)
                session_dir.mkdir(parents=True, exist_ok=True)
                metadata_file = session_dir / "metadata.json"
                meta = {}
                if metadata_file.exists():
                    try:
                        with open(metadata_file, "r", encoding="utf-8") as f:
                            meta = json.load(f)
                    except Exception:
                        meta = {}

                token_usage = meta.get("token_usage", {})
                if not isinstance(token_usage, dict):
                    token_usage = {}

                tot_tokens = max(0, prompt_tokens) + max(0, completion_tokens)
                p_tokens = max(0, prompt_tokens)
                c_tokens = max(0, completion_tokens)
                cost = max(0.0, cost_usd)
                agent = agent_name or "main_agent"

                token_usage["total_tokens"] = token_usage.get("total_tokens", 0) + tot_tokens
                token_usage["prompt_tokens"] = token_usage.get("prompt_tokens", 0) + p_tokens
                token_usage["completion_tokens"] = token_usage.get("completion_tokens", 0) + c_tokens
                token_usage["estimated_cost_usd"] = round(token_usage.get("estimated_cost_usd", 0.0) + cost, 6)

                # by_model breakdown
                by_model = token_usage.setdefault("by_model", {})
                m_entry = by_model.setdefault(model, {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "estimated_cost_usd": 0.0,
                    "calls_count": 0,
                })
                m_entry["prompt_tokens"] += p_tokens
                m_entry["completion_tokens"] += c_tokens
                m_entry["total_tokens"] += tot_tokens
                m_entry["estimated_cost_usd"] = round(m_entry["estimated_cost_usd"] + cost, 6)
                m_entry["calls_count"] += 1

                # by_agent breakdown (with model tagged)
                by_agent = token_usage.setdefault("by_agent", {})
                a_entry = by_agent.setdefault(agent, {
                    "model": model,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "calls_count": 0,
                })
                a_entry["model"] = model
                a_entry["prompt_tokens"] += p_tokens
                a_entry["completion_tokens"] += c_tokens
                a_entry["total_tokens"] += tot_tokens
                a_entry["cost_usd"] = round(a_entry["cost_usd"] + cost, 6)
                a_entry["calls_count"] += 1

                meta["token_usage"] = token_usage
                meta["last_activity"] = datetime.now().isoformat()
                meta.setdefault("session_id", session_id)
                meta.setdefault("version", "1.0")

                with open(metadata_file, "w", encoding="utf-8") as f:
                    json.dump(meta, f, indent=2, ensure_ascii=False)

                return True, None
        except Exception as e:
            logger.error(f"Error recording token usage for {session_id}: {e}", exc_info=True)
            return False, str(e)

    def get_session_token_usage(self, session_id: str) -> Dict[str, Any]:
        """Retrieve token usage dictionary for a session."""
        meta = self.get_metadata(session_id)
        if meta and isinstance(meta.get("token_usage"), dict):
            return meta["token_usage"]
        return {
            "total_tokens": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "estimated_cost_usd": 0.0,
            "by_model": {},
            "by_agent": {},
        }

    def export_session(
        self,
        session_id: str,
        output_path: str
    ) -> Tuple[bool, Optional[str]]:
        """
        Export session as a compressed archive.

        Args:
            session_id: Session identifier
            output_path: Path for output archive (without extension)

        Returns:
            Tuple of (success, error_message)
        """
        if not self._validate_session_id(session_id):
            return False, "Invalid session ID"

        try:
            session_dir = self._get_session_dir(session_id)

            if not session_dir.exists():
                return False, f"Session {session_id} not found"

            # Create zip archive
            archive_path = shutil.make_archive(
                output_path,
                'zip',
                self.base_dir,
                session_id
            )

            logger.info(f"Session {session_id} exported to {archive_path}")
            return True, None

        except Exception as e:
            error_msg = f"Error exporting session {session_id}: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, error_msg

    def import_session(
        self,
        archive_path: str,
        new_session_id: Optional[str] = None
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """
        Import session from a compressed archive.

        Args:
            archive_path: Path to archive file
            new_session_id: Optional new session ID (generates one if not provided)

        Returns:
            Tuple of (success, session_id, error_message)
        """
        try:
            import zipfile
            import uuid

            archive_path = Path(archive_path)
            if not archive_path.exists():
                return False, None, f"Archive not found: {archive_path}"

            # Extract to temporary directory
            temp_dir = self.base_dir / f"temp_import_{uuid.uuid4().hex[:8]}"
            temp_dir.mkdir(parents=True, exist_ok=True)

            try:
                with zipfile.ZipFile(archive_path, 'r') as zip_ref:
                    zip_ref.extractall(temp_dir)

                # Find the session directory (should be the only directory)
                session_dirs = [d for d in temp_dir.iterdir() if d.is_dir()]
                if not session_dirs:
                    return False, None, "No session directory found in archive"

                extracted_dir = session_dirs[0]

                # Validate session files
                session_file = extracted_dir / "session.json"
                if not session_file.exists():
                    return False, None, "Invalid session archive: missing session.json"

                # Generate new session ID if needed
                if new_session_id is None:
                    new_session_id = str(uuid.uuid4())

                if not self._validate_session_id(new_session_id):
                    return False, None, "Invalid session ID"

                # Check for conflicts
                target_dir = self._get_session_dir(new_session_id)
                if target_dir.exists():
                    return False, None, f"Session {new_session_id} already exists"

                # Move to final location
                shutil.move(str(extracted_dir), str(target_dir))

                # Update session ID in files
                with open(target_dir / "session.json", 'r', encoding='utf-8') as f:
                    session_data = json.load(f)
                
                # Update metadata if exists
                metadata_file = target_dir / "metadata.json"
                if metadata_file.exists():
                    with open(metadata_file, 'r', encoding='utf-8') as f:
                        metadata = json.load(f)
                    metadata['session_id'] = new_session_id
                    with open(metadata_file, 'w', encoding='utf-8') as f:
                        json.dump(metadata, f, indent=2, ensure_ascii=False)

                logger.info(f"Session imported as {new_session_id}")
                return True, new_session_id, None

            finally:
                # Clean up temp directory
                if temp_dir.exists():
                    shutil.rmtree(temp_dir)

        except Exception as e:
            error_msg = f"Error importing session: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return False, None, error_msg

    def cleanup_old_sessions(self, days_old: int = 30) -> int:
        """
        Clean up sessions older than specified days.

        Args:
            days_old: Number of days to keep sessions

        Returns:
            Number of sessions cleaned up
        """
        count = 0
        current_time = datetime.now().timestamp()
        cutoff_time = current_time - (days_old * 24 * 60 * 60)

        try:
            for session_dir in self.base_dir.iterdir():
                if not session_dir.is_dir():
                    continue

                # Check last activity from metadata
                metadata_file = session_dir / "metadata.json"
                if metadata_file.exists():
                    try:
                        with open(metadata_file, 'r', encoding='utf-8') as f:
                            metadata = json.load(f)
                        last_activity = metadata.get('last_activity', '')
                        if last_activity:
                            last_time = datetime.fromisoformat(last_activity).timestamp()
                            if last_time < cutoff_time:
                                shutil.rmtree(session_dir)
                                count += 1
                                logger.info(f"Cleaned up old session: {session_dir.name}")
                    except Exception as e:
                        logger.warning(f"Error checking session {session_dir.name}: {e}")
                else:
                    # Fall back to directory modification time
                    mtime = session_dir.stat().st_mtime
                    if mtime < cutoff_time:
                        shutil.rmtree(session_dir)
                        count += 1
                        logger.info(f"Cleaned up old session: {session_dir.name}")

            logger.info(f"Cleanup complete: {count} sessions removed")
            return count

        except Exception as e:
            logger.error(f"Error during cleanup: {e}", exc_info=True)
            return count


_default_persistence: Optional[SessionPersistence] = None


def get_session_persistence() -> SessionPersistence:
    """Get or create singleton SessionPersistence instance."""
    global _default_persistence
    if _default_persistence is None:
        _default_persistence = SessionPersistence()
    return _default_persistence


def record_token_usage(
    session_id: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cost_usd: float = 0.0,
    agent_name: str = "main_agent",
) -> Tuple[bool, Optional[str]]:
    """Record token usage into the session persistence store."""
    return get_session_persistence().record_token_usage(
        session_id=session_id,
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=cost_usd,
        agent_name=agent_name,
    )


def get_session_token_usage(session_id: str) -> Dict[str, Any]:
    """Retrieve token usage for a session."""
    return get_session_persistence().get_session_token_usage(session_id)
