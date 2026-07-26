"""
Episodic Memory Store
=====================
Backend for the NOC agent's episodic memory system.

Design:
  - Primary store  : one JSON file per episode under ~/.net-deepagent/episodic_memory/
  - Semantic sidecar: ChromaDB collection "episodic_memory" — lessons + tags embedded
                      at close time, used for natural-language recall queries.

Schema is enforced by Pydantic at write time. No schema enforcement in the file store itself.

Write contract (from episodic_memory.md):
  - Executor node  : open → add_step(s) → close
  - Compressor node: add_lessons  (also triggers ChromaDB embedding)
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import chromadb
from chromadb.config import Settings
from pydantic import BaseModel, Field, model_validator
from net_deepagent_cli.communication.logger import setup_logger

_logger = setup_logger("episodic_memory_store")


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class TriggerSource(str, Enum):
    human = "human"
    alert = "alert"
    scheduled = "scheduled"
    self_ = "self"
    another_agent = "another_agent"


class ActionType(str, Enum):
    ran_command = "ran_command"
    api_call = "api_call"
    human_escalation = "human_escalation"
    ticket_update = "ticket_update"
    config_change = "config_change"
    lookup = "lookup"
    decision = "decision"


class OutcomeStatus(str, Enum):
    resolved = "resolved"
    escalated = "escalated"
    failed = "failed"
    deferred = "deferred"
    in_progress = "in_progress"


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class EpisodeTrigger(BaseModel):
    source: TriggerSource
    description: str
    raw_input: Optional[str] = None


class EpisodeEntity(BaseModel):
    name: str
    ip: Optional[str] = None
    site: Optional[str] = None
    role: Optional[str] = None
    vendor: Optional[str] = None
    platform: Optional[str] = None


class EpisodeStep(BaseModel):
    seq: int
    ts: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    action: ActionType
    tool: str
    input: str
    output: str
    observation: str


class EpisodeOutcome(BaseModel):
    status: OutcomeStatus
    summary: str
    root_cause: Optional[str] = None
    resolution: Optional[str] = None
    ticket_ref: Optional[str] = None


class EpisodeDocument(BaseModel):
    id: str = Field(alias="_id")
    schema_version: str = "1.0"
    started_at: str
    ended_at: Optional[str] = None
    duration_s: Optional[int] = None
    trigger: EpisodeTrigger
    entities: List[EpisodeEntity] = Field(default_factory=list)
    steps: List[EpisodeStep] = Field(default_factory=list)
    outcome: Optional[EpisodeOutcome] = None
    lessons: List[str] = Field(default_factory=list)
    agent_id: str
    author: Optional[str] = None        # username of the episode owner
    is_public: bool = False             # if True, visible to all users in semantic recall
    confidence: Optional[float] = None
    human_in_loop: bool = False
    tags: List[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}

    def to_json_dict(self) -> Dict[str, Any]:
        """Serialise to a dict using the '_id' alias, ready for JSON storage."""
        return self.model_dump(by_alias=True)


# ---------------------------------------------------------------------------
# Helper: simple ChromaDB semantic sidecar
# ---------------------------------------------------------------------------

class _EpisodicSemanticIndex:
    """
    ChromaDB sidecar that indexes episode lessons + tags for semantic search.
    Requires OPENAI_API_KEY in the environment (same requirement as ArchiverRetriever).
    Falls back gracefully if the key is missing.
    """

    COLLECTION_NAME = "episodic_memory"

    def __init__(self, persist_directory: str) -> None:
        self._client = chromadb.PersistentClient(
            path=persist_directory,
            settings=Settings(anonymized_telemetry=False),
        )
        self._collection = self._client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
        self._embedder = None  # lazy-initialised

    def _get_embedder(self):
        if self._embedder is None:
            from openai import OpenAI  # local import — avoids hard dependency at module load
            self._embedder = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        return self._embedder

    def _embed(self, texts: List[str]) -> List[List[float]]:
        client = self._get_embedder()
        response = client.embeddings.create(
            input=texts,
            model="text-embedding-3-small",
        )
        return [e.embedding for e in response.data]

    def index_episode(self, episode_id: str, lessons: List[str], tags: List[str],
                      agent_id: str, entities: List[str],
                      author: Optional[str] = None, is_public: bool = False) -> None:
        """
        Embed the episode's lessons and tags into the ChromaDB collection.
        Each lesson becomes its own document; tags are appended as a single extra doc.
        """
        docs: List[str] = []
        ids: List[str] = []
        metadatas: List[Dict[str, Any]] = []

        base_meta = {
            "episode_id": episode_id,
            "agent_id": agent_id,
            "entities": ", ".join(entities),
            "tags": ", ".join(tags),
            "author": author or "local_admin",
            "is_public": is_public,
        }

        for i, lesson in enumerate(lessons):
            docs.append(lesson)
            ids.append(f"{episode_id}_lesson_{i}")
            metadatas.append({**base_meta, "type": "lesson"})

        if tags:
            docs.append(" ".join(tags))
            ids.append(f"{episode_id}_tags")
            metadatas.append({**base_meta, "type": "tags"})

        if not docs:
            return

        embeddings = self._embed(docs)
        self._collection.add(ids=ids, embeddings=embeddings, documents=docs, metadatas=metadatas)

    def semantic_search(
        self, query: str, top_k: int = 5,
        username: Optional[str] = None, is_admin: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Find the most semantically similar lessons/tags.
        Non-admin users see only their own episodes plus public ones.
        Admin sees all episodes.
        Returns list of {episode_id, document, score, type}.
        """
        emb = self._embed([query])[0]
        where = None
        if username and not is_admin:
            where = {"$or": [{"author": {"$eq": username}}, {"is_public": {"$eq": True}}]}
        results = self._collection.query(
            query_embeddings=[emb], n_results=top_k,
            where=where if where else None,
        )

        hits: List[Dict[str, Any]] = []
        if not results["ids"] or not results["ids"][0]:
            return hits

        for doc_id, doc, meta, dist in zip(
            results["ids"][0],
            results["documents"][0],
            results["metadatas"][0],
            results["distances"][0],
        ):
            hits.append({
                "episode_id": meta.get("episode_id"),
                "snippet": doc,
                "score": round(1.0 - dist, 4),
                "type": meta.get("type"),
                "tags": meta.get("tags", ""),
                "entities": meta.get("entities", ""),
            })
        return hits


# ---------------------------------------------------------------------------
# Main store class
# ---------------------------------------------------------------------------

class EpisodicMemoryStore:
    """
    High-level interface for episodic memory.

    Primary store:  JSON files in <storage_root>/episodes/
    Semantic sidecar: ChromaDB in <storage_root>/chroma/
    """

    SCHEMA_VERSION = "1.0"

    def __init__(self, storage_root: Optional[str] = None, username: Optional[str] = None) -> None:
        if not storage_root:
            storage_root = str(Path.home() / ".net-deepagent" / "episodic_memory")

        self._root = Path(storage_root)

        # Resolve current user for per-user directory scoping
        self._username = username
        if not self._username:
            try:
                from rbac.models import current_authz
                authz = current_authz.get()
                if authz and authz.username:
                    self._username = authz.username
            except Exception:
                pass
        if not self._username:
            try:
                import sys
                if "streamlit" in sys.modules:
                    import streamlit as st
                    if getattr(st, "session_state", None):
                        self._username = st.session_state.get("username")
            except Exception:
                pass

        # Per-user directory if we have a username
        if self._username:
            self._episodes_dir = self._root / "episodes" / self._username
        else:
            self._episodes_dir = self._root / "episodes"

        self._episodes_dir.mkdir(parents=True, exist_ok=True)

        try:
            os.chmod(self._root, 0o700)
            os.chmod(self._episodes_dir, 0o700)
        except Exception:
            pass

        # Semantic sidecar — initialise lazily on first use
        self._chroma_dir = str(self._root / "chroma")
        self._semantic: Optional[_EpisodicSemanticIndex] = None

    # ------------------------------------------------------------------
    # Semantic sidecar — lazy init with graceful degradation
    # ------------------------------------------------------------------

    def _get_semantic(self) -> Optional[_EpisodicSemanticIndex]:
        if self._semantic is None:
            try:
                self._semantic = _EpisodicSemanticIndex(self._chroma_dir)
            except Exception:
                pass
        return self._semantic

    # ------------------------------------------------------------------
    # File-store helpers
    # ------------------------------------------------------------------

    def _episode_path(self, episode_id: str) -> Path:
        return self._episodes_dir / f"{episode_id}.json"

    def _load(self, episode_id: str) -> Dict[str, Any]:
        path = self._episode_path(episode_id)
        if not path.exists():
            raise FileNotFoundError(f"Episode not found: {episode_id}")
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def _save(self, doc: Dict[str, Any]) -> None:
        episode_id = doc["_id"]
        path = self._episode_path(episode_id)
        with path.open("w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Write contract — executor node
    # ------------------------------------------------------------------

    def open_episode(
        self,
        trigger: EpisodeTrigger,
        entities: List[EpisodeEntity],
        agent_id: str,
    ) -> str:
        """
        Start a new episode. Returns the generated episode_id.
        The caller should persist this ID and use it for all subsequent calls.
        """
        episode_id = f"ep_{uuid.uuid4()}"
        doc = EpisodeDocument(
            **{
                "_id": episode_id,
                "schema_version": self.SCHEMA_VERSION,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "trigger": trigger,
                "entities": entities,
                "agent_id": agent_id,
                "author": self._username or "local_admin",
            }
        )
        self._save(doc.to_json_dict())
        entity_labels = ", ".join(
            f"{e.name}" + (f" ({e.site})" if e.site else "")
            for e in entities
        ) or "(no entities)"
        _logger.info(
            f"[EPISODIC MEMORY SAVED] Episode opened {episode_id} "
            f"| agent={agent_id} | trigger={trigger.source.value} "
            f"| entities=[{entity_labels}]"
        )
        return episode_id

    def add_step(self, episode_id: str, step: EpisodeStep) -> int:
        """
        Append a step to an existing episode. Returns the new step count.
        """
        raw = self._load(episode_id)
        steps = raw.get("steps", [])
        step_dict = step.model_dump()
        steps.append(step_dict)
        raw["steps"] = steps
        self._save(raw)
        _logger.info(
            f"[EPISODIC MEMORY SAVED] Step {len(steps)} recorded {episode_id} "
            f"| action={step.action.value} | tool={step.tool}"
        )
        return len(steps)

    def close_episode(
        self,
        episode_id: str,
        outcome: EpisodeOutcome,
        human_in_loop: bool = False,
        confidence: float = 0.5,
        tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Finalise the episode. Computes duration_s automatically.
        Returns the closed episode document.
        """
        raw = self._load(episode_id)

        ended_at = datetime.now(timezone.utc)
        started_at = datetime.fromisoformat(raw["started_at"])
        duration_s = int((ended_at - started_at).total_seconds())

        raw["ended_at"] = ended_at.isoformat()
        raw["duration_s"] = duration_s
        raw["outcome"] = outcome.model_dump()
        raw["human_in_loop"] = human_in_loop
        raw["confidence"] = confidence
        raw["tags"] = tags or []

        self._save(raw)
        tag_str = ", ".join(tags or []) or "(none)"
        _logger.info(
            f"[EPISODIC MEMORY SAVED] Episode closed {episode_id} "
            f"| status={outcome.status.value} | duration={duration_s}s "
            f"| tags=[{tag_str}]"
        )
        return raw

    # ------------------------------------------------------------------
    # Write contract — compressor node
    # ------------------------------------------------------------------

    def add_lessons(self, episode_id: str, lessons: List[str]) -> Dict[str, Any]:
        """
        Write distilled lessons to the episode and embed them (+ tags) into ChromaDB.
        Returns the updated episode document.
        """
        raw = self._load(episode_id)
        raw["lessons"] = lessons
        self._save(raw)

        # Semantic embedding — best-effort
        _chroma_ok = False
        try:
            semantic = self._get_semantic()
            if semantic:
                entity_names = [e.get("name", "") for e in raw.get("entities", [])]
                semantic.index_episode(
                    episode_id=episode_id,
                    lessons=lessons,
                    tags=raw.get("tags", []),
                    agent_id=raw.get("agent_id", ""),
                    entities=entity_names,
                    author=raw.get("author", self._username or "local_admin"),
                    is_public=raw.get("is_public", False),
                )
                _chroma_ok = True
        except Exception:
            pass  # degrade gracefully

        _logger.info(
            f"[EPISODIC MEMORY SAVED] {len(lessons)} lesson(s) written {episode_id} "
            f"| ChromaDB embedded: {'yes' if _chroma_ok else 'no'} "
            f"| preview: \"{lessons[0][:80]}...\"" if lessons else ""
        )
        return raw

    # ------------------------------------------------------------------
    # Read-path
    # ------------------------------------------------------------------

    def get_episode(self, episode_id: str) -> Dict[str, Any]:
        """Fetch a single episode by ID."""
        raw = self._load(episode_id)
        outcome_status = (raw.get("outcome") or {}).get("status", "open")
        steps_count = len(raw.get("steps", []))
        _logger.info(
            f"[EPISODIC MEMORY FOUND] Episode retrieved {episode_id} "
            f"| outcome={outcome_status} | steps={steps_count}"
        )
        return raw

    def search_episodes(
        self,
        device_name: Optional[str] = None,
        device_ip: Optional[str] = None,
        site: Optional[str] = None,
        outcome_status: Optional[str] = None,
        tag: Optional[str] = None,
        agent_id: Optional[str] = None,
        author: Optional[str] = None,
        is_admin: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        Filter episodes from the JSON file store.
        Returns lightweight summaries (no steps[] body) sorted newest-first.
        """
        results: List[Dict[str, Any]] = []

        # Walk episode files — scoped to user dir unless admin
        effective_author = author or self._username
        if is_admin:
            # Admin: walk all user subdirs + root episodes dir
            base = self._root / "episodes"
            all_files = list(base.rglob("ep_*.json"))
        elif effective_author:
            # Non-admin: only their own subdir
            user_dir = self._root / "episodes" / effective_author
            all_files = list(user_dir.glob("ep_*.json")) if user_dir.exists() else []
        else:
            # Fallback: current episodes dir
            all_files = list(self._episodes_dir.glob("ep_*.json"))

        files = sorted(all_files, key=lambda p: p.stat().st_mtime, reverse=True)

        for path in files:
            try:
                with path.open("r", encoding="utf-8") as f:
                    raw = json.load(f)
            except Exception:
                continue

            # --- filters ---
            if device_name:
                names = [e.get("name", "") for e in raw.get("entities", [])]
                if not any(device_name.lower() in n.lower() for n in names):
                    continue

            if device_ip:
                ips = [e.get("ip", "") for e in raw.get("entities", [])]
                if device_ip not in ips:
                    continue

            if site:
                sites = [e.get("site", "") for e in raw.get("entities", [])]
                if not any(site.lower() in s.lower() for s in sites if s):
                    continue

            if outcome_status:
                outcome = raw.get("outcome") or {}
                if outcome.get("status") != outcome_status:
                    continue

            if tag:
                if tag.lower() not in [t.lower() for t in raw.get("tags", [])]:
                    continue

            if agent_id:
                if raw.get("agent_id") != agent_id:
                    continue

            # Build lightweight summary (omit steps[])
            summary = {
                "_id": raw.get("_id"),
                "started_at": raw.get("started_at"),
                "ended_at": raw.get("ended_at"),
                "duration_s": raw.get("duration_s"),
                "agent_id": raw.get("agent_id"),
                "trigger": raw.get("trigger"),
                "entities": raw.get("entities"),
                "outcome": raw.get("outcome"),
                "tags": raw.get("tags"),
                "human_in_loop": raw.get("human_in_loop"),
                "confidence": raw.get("confidence"),
                "lessons_count": len(raw.get("lessons", [])),
                "steps_count": len(raw.get("steps", [])),
            }
            results.append(summary)

        result_page = results[offset: offset + limit]

        # Build a compact filter description for the log line
        active_filters = ", ".join(
            f"{k}={v}" for k, v in {
                "device": device_name, "ip": device_ip, "site": site,
                "status": outcome_status, "tag": tag, "agent": agent_id,
            }.items() if v
        ) or "(none)"

        if result_page:
            _logger.info(
                f"[EPISODIC MEMORY FOUND] {len(result_page)} episode(s) matched "
                f"| filters: {active_filters}"
            )
        else:
            _logger.info(
                f"[EPISODIC MEMORY MISS] No episodes matched "
                f"| filters: {active_filters}"
            )

        return result_page

    def semantic_search(
        self, query: str, top_k: int = 5,
        is_admin: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Semantic search over embedded lessons and tags.
        Non-admin users see only their own episodes plus public ones.
        Admin sees all.
        Returns list of hits with episode_id, snippet, and similarity score.
        """
        semantic = self._get_semantic()
        if not semantic:
            raise RuntimeError(
                "ChromaDB semantic index unavailable. "
                "Ensure OPENAI_API_KEY is set and chromadb is installed."
            )
        hits = semantic.semantic_search(
            query, top_k=top_k,
            username=self._username if not is_admin else None,
            is_admin=is_admin,
        )
        if hits:
            top = hits[0]
            _logger.info(
                f"[EPISODIC MEMORY FOUND] {len(hits)} semantic hit(s) for: '{query}' "
                f"| top score={top['score']} (episode={top['episode_id']})"
            )
        else:
            _logger.info(
                f"[EPISODIC MEMORY MISS] No semantic hits for: '{query}'"
            )
        return hits
