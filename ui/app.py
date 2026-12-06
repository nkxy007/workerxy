from pathlib import Path
import sys

# Set the source root before dependencies can cache another checkout's packages.
WORKERXY_ROOT = str(Path(__file__).resolve().parents[1])
while WORKERXY_ROOT in sys.path:
    sys.path.remove(WORKERXY_ROOT)
sys.path.insert(0, WORKERXY_ROOT)

import streamlit as st
import time
from datetime import datetime
import asyncio
import os
import uuid
import logging
import json
import yaml
import streamlit.components.v1 as components
from PIL import Image


# Configure logging
logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

# Shared trace store (written by AgentService and TUI TaskManager)
from services.trace_db import get_trace_db as _get_trace_db

# Initialize credentials early so aliases are loaded
from utils.credentials_helper import get_helper
get_helper(use_vault=False)

from services.agent_service import AgentService
from utils.skill_control import get_skill_state, set_skill_state
import threading
from tools_helpers.voice_helper import VoiceHelper

logger.info("="*50)
logger.info("Streamlit UI Starting")
logger.info("="*50)

# Page configuration
BASE_DIR = Path(__file__).parent
img = Image.open(BASE_DIR / "favicon.png")

SKILLS_DIR = Path.home() / '.net-deepagent' / 'net-agent' / 'skills'
SKILLS_DIR.mkdir(parents=True, exist_ok=True)
DEFAULT_SKILLS_DIR = Path(__file__).parent.parent / 'skills'

SUBAGENTS_DIR = Path.home() / '.net-deepagent' / 'net-agent' / 'subagents'
SUBAGENTS_DIR.mkdir(parents=True, exist_ok=True)

st.set_page_config(
    page_title="WorkerXY AI Assistant",
    page_icon=img,
    layout="wide",
    initial_sidebar_state="expanded"
)

# Custom CSS for modern styling
st.markdown("""
<style>
    /* Main container styling */
    .main {
        background-color: #f8f9fa;
    }
    
    /* Sidebar styling */
    [data-testid="stSidebar"] {
        background-color: #ffffff;
        border-right: 1px solid #e0e0e0;
    }
    
    /* Chat message styling */
    .chat-message {
        padding: 1.2rem;
        border-radius: 12px;
        margin-bottom: 1rem;
        display: flex;
        flex-direction: column;
        box-shadow: 0 2px 4px rgba(0,0,0,0.05);
    }
    
    .user-message {
        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
        color: white;
        margin-left: 20%;
    }
    
    .assistant-message {
        background-color: #ffffff;
        border: 1px solid #e0e0e0;
        margin-right: 20%;
    }
    
    /* Custom button styling */
    .stButton>button {
        border-radius: 8px;
        border: none;
        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
        color: white;
        font-weight: 500;
        padding: 0.6rem 1.2rem;
        transition: all 0.3s ease;
    }
    
    .stButton>button:hover {
        transform: translateY(-2px);
        box-shadow: 0 4px 12px rgba(102, 126, 234, 0.4);
    }
    
    /* Tab styling */
    .stTabs [data-baseweb="tab-list"] {
        gap: 8px;
        background-color: #ffffff;
        border-radius: 10px;
        padding: 8px;
    }
    
    .stTabs [data-baseweb="tab"] {
        border-radius: 8px;
        padding: 8px 16px;
        font-weight: 500;
    }
    
    /* File uploader styling */
    [data-testid="stFileUploader"] {
        background-color: #ffffff;
        border-radius: 10px;
        padding: 1rem;
        border: 2px dashed #e0e0e0;
    }
    
    /* Metric card styling */
    [data-testid="stMetricValue"] {
        font-size: 1.8rem;
        font-weight: 600;
        color: #667eea;
    }
    
    /* Header styling */
    h1 {
        color: #2c3e50;
        font-weight: 700;
    }
    
    h2, h3 {
        color: #34495e;
    }
    
    /* Success/info boxes */
    .stSuccess, .stInfo {
        border-radius: 10px;
    }
</style>
""", unsafe_allow_html=True)


# Helper functions for async operations
@st.cache_resource
def get_agent_service():
    """Initialize and return singleton AgentService."""
    logger.info("Getting AgentService singleton")
    service = AgentService()
    logger.info(f"AgentService instance: {service}")
    return service


def start_voice_server(_agent_service):
    """Start the aiohttp voice WebSocket server as a daemon thread (once per process)."""
    from ui.voice_server import start_server_thread
    return start_server_thread(_agent_service)


@st.cache_resource
def start_automata_manager(_agent_service):
    """Start AutomataManager on a dedicated background loop (once per process).
    Must be called after _agent_service.initialize() has completed."""
    try:
        _agent_service.start_automata_background(agent_name="net-agent")
        logger.info("Automata background manager started from Streamlit.")
    except Exception as e:
        logger.error(f"Failed to start AutomataManager: {e}", exc_info=True)
    return True


def run_async(coro):
    """Run async coroutine in sync context."""
    logger.debug(f"Running async coroutine: {coro}")
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        result = loop.run_until_complete(coro)
        logger.debug(f"Async coroutine completed successfully")
        return result
    except Exception as e:
        logger.error(f"Async coroutine failed: {e}", exc_info=True)
        raise
    finally:
        loop.close()


def play_notification_sound(message: str = "WorkerXY has finished"):
    """Inject browser-native audio notification via Web Audio API + speechSynthesis.

    Plays a two-tone chime followed by a spoken announcement.
    All audio is rendered in the user's browser — zero server-side dependencies.

    Key implementation details:
    - A millisecond nonce forces Streamlit to re-render the iframe every call
      (without it, identical HTML is deduplicated and JS won't re-execute).
    - Speech is called immediately (no setTimeout) so it starts before
      st.rerun() can destroy the iframe.

    Args:
        message: Text spoken by the browser after the chime.
    """
    nonce = int(time.time() * 1000)
    js = f"""
    <script>
    // nonce: {nonce}
    (function() {{
        // Two-tone chime via AudioContext
        try {{
            var ctx = new (window.AudioContext || window.webkitAudioContext)();
            var now = ctx.currentTime;
            var osc1 = ctx.createOscillator();
            var gain1 = ctx.createGain();
            osc1.frequency.value = 587.33;
            osc1.type = 'sine';
            gain1.gain.setValueAtTime(0.3, now);
            gain1.gain.exponentialRampToValueAtTime(0.01, now + 0.3);
            osc1.connect(gain1).connect(ctx.destination);
            osc1.start(now);
            osc1.stop(now + 0.3);
            var osc2 = ctx.createOscillator();
            var gain2 = ctx.createGain();
            osc2.frequency.value = 880;
            osc2.type = 'sine';
            gain2.gain.setValueAtTime(0.3, now + 0.15);
            gain2.gain.exponentialRampToValueAtTime(0.01, now + 0.5);
            osc2.connect(gain2).connect(ctx.destination);
            osc2.start(now + 0.15);
            osc2.stop(now + 0.5);
        }} catch(e) {{ console.warn('chime error', e); }}

        // Spoken announcement — called immediately so it starts before
        // st.rerun() can destroy this iframe. Try parent window first,
        // then fall back to iframe window.
        function doSpeak(win) {{
            try {{
                var synth = win.speechSynthesis;
                if (!synth) return false;
                synth.cancel();
                var u = new win.SpeechSynthesisUtterance("{message}");
                u.rate = 1.1;
                u.pitch = 1.0;
                u.volume = 0.8;
                synth.speak(u);
                return true;
            }} catch(e) {{ return false; }}
        }}
        // Try parent first (survives iframe teardown), then self
        if (!doSpeak(window.parent)) doSpeak(window);
    }})();
    </script>
    """
    components.html(js, height=0, width=0)


# RBAC Multi-User resolution for Streamlit UI
is_multi_user = (
    os.environ.get("WORKERXY_MULTI_USER", "").lower() in ("1", "true", "yes")
    or "--multi-user" in sys.argv
    or st.session_state.get("multi_user_mode", False)
)

if is_multi_user:
    st.session_state["multi_user_mode"] = True
    if "authz" not in st.session_state:
        from rbac import (
            resolve_permissions,
            log_audit_resolution,
            verify_password,
            load_sso_config,
            is_keycloak_reachable,
            build_auth_url,
        )
        from rbac.sso import exchange_code, validate_id_token, resolve_sso_user
        from rbac import get_repository
        import secrets as _secrets

        sso_config = load_sso_config()

        # ── Step 1: Handle OAuth callback inline ──────────────────────────────
        # Keycloak redirects the browser back to the Streamlit URL with
        # ?code=...&state=... appended. We catch that here, do the token
        # exchange server-side (internal URL → Keycloak), then clear the params.
        if sso_config:
            _code_param  = st.query_params.get("code")
            _state_param = st.query_params.get("state")

            if _code_param and _state_param:
                # CSRF: verify state matches what we stored before the redirect
                _expected_state = st.session_state.get("sso_state")
                if _expected_state and _expected_state != _state_param:
                    st.error("❌ SSO state mismatch — possible CSRF. Please try again.")
                    st.query_params.clear()
                    st.stop()
                try:
                    _token_resp = exchange_code(sso_config, _code_param)
                    _id_token   = _token_resp.get("id_token")
                    if not _id_token:
                        raise ValueError("No id_token received from Keycloak.")
                    _claims   = validate_id_token(_id_token, sso_config)
                    _repo     = get_repository()
                    _sso_user = resolve_sso_user(_claims, sso_config, _repo)
                    _authz    = resolve_permissions(_sso_user.username, repo=_repo)
                    log_audit_resolution(_authz)
                    st.session_state["username"] = _sso_user.username
                    st.session_state["authz"]    = _authz
                    st.session_state.pop("sso_state", None)
                    st.query_params.clear()
                    st.rerun()
                except Exception as _exc:
                    logger.error(f"SSO callback processing failed: {_exc}", exc_info=True)
                    st.error(f"❌ SSO Login Failed: {_exc}")
                    st.query_params.clear()

            # Surface any error redirected back from Keycloak itself
            _kc_error = st.query_params.get("error")
            if _kc_error:
                _kc_error_desc = st.query_params.get("error_description", "")
                st.error(f"❌ Keycloak Error: {_kc_error} — {_kc_error_desc}")
                st.query_params.clear()

        # ── Step 2: Render login form ─────────────────────────────────────────
        st.markdown("### 🔐 WorkerXY Multi-User Login")

        sso_available = bool(sso_config) and is_keycloak_reachable(sso_config)

        col_local, col_sso = st.columns(2)

        with col_local:
            st.markdown("#### 🔑 Local Account")
            username_input = st.text_input("Username", key="ui_login_username")
            password_input = st.text_input("Password", type="password", key="ui_login_password")
            if st.button("Log In (Local)", type="primary"):
                if username_input.strip():
                    if not verify_password(username_input.strip(), password_input):
                        st.error("❌ Invalid username or password.")
                    else:
                        resolved_authz = resolve_permissions(username_input.strip())
                        log_audit_resolution(resolved_authz)
                        st.session_state["username"] = username_input.strip()
                        st.session_state["authz"]    = resolved_authz
                        st.rerun()
                else:
                    st.warning("Please enter a valid username.")

        with col_sso:
            st.markdown("#### 🌐 Single Sign-On (SSO)")
            if sso_available:
                _state_val = _secrets.token_urlsafe(16)
                st.session_state["sso_state"] = _state_val
                _auth_url = build_auth_url(sso_config, _state_val)
                st.link_button("🌐 Login with Keycloak", url=_auth_url, use_container_width=True)
                st.caption("Redirects to Keycloak. You will be returned here after login.")
            else:
                st.info("⚠️ SSO unavailable — Keycloak not reachable or disabled.")

        st.stop()
    else:
        authz = st.session_state["authz"]
else:
    if "authz" not in st.session_state:
        from rbac import get_admin_resource_set
        st.session_state["authz"] = get_admin_resource_set(username=os.environ.get("WORKERXY_USER", os.getlogin()))
    authz = st.session_state["authz"]

from rbac.models import current_authz
current_authz.set(authz)

# Initialize AgentService
logger.info("Getting agent service...")
agent_service = get_agent_service()
logger.info(f"Agent service retrieved: {agent_service is not None}")

# Initialize session state variables
if 'session_id' not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())
if 'selected_model' not in st.session_state:
    st.session_state.selected_model = agent_service.get_default_models()['main_model']
if 'selected_subagent_model' not in st.session_state:
    st.session_state.selected_subagent_model = agent_service.get_default_models().get('subagent_model', agent_service.get_available_models()[0] if agent_service.get_available_models() else None)
if 'proxy_base_url' not in st.session_state:
    st.session_state.proxy_base_url = None
if 'proxy_no_verify' not in st.session_state:
    st.session_state.proxy_no_verify = False
if 'proxy_enabled' not in st.session_state:
    st.session_state.proxy_enabled = False
if 'proxy_main_model_name' not in st.session_state:
    st.session_state.proxy_main_model_name = ""
if 'proxy_subagent_model_name' not in st.session_state:
    st.session_state.proxy_subagent_model_name = ""
if 'previous_main_model' not in st.session_state:
    st.session_state.previous_main_model = agent_service.get_default_models()['main_model']
if 'previous_subagent_model' not in st.session_state:
    st.session_state.previous_subagent_model = agent_service.get_default_models().get('subagent_model', agent_service.get_available_models()[0] if agent_service.get_available_models() else None)
if 'selected_rag_llm' not in st.session_state:
    st.session_state.selected_rag_llm = os.environ.get("RAG_LLM", getattr(agent_service, "default_rag_llm", "gpt-5.6-terra-medium"))
if 'previous_rag_llm' not in st.session_state:
    st.session_state.previous_rag_llm = st.session_state.selected_rag_llm
if 'selected_rag_embedding' not in st.session_state:
    st.session_state.selected_rag_embedding = os.environ.get("RAG_EMBEDDING", getattr(agent_service, "default_rag_embedding", "text-embedding-3-small"))
if 'previous_rag_embedding' not in st.session_state:
    st.session_state.previous_rag_embedding = st.session_state.selected_rag_embedding
if 'selected_vision_model' not in st.session_state:
    st.session_state.selected_vision_model = os.environ.get("VISION_MODEL", agent_service.get_default_models().get("vision_model", "gemini-3.5-flash"))
if 'previous_vision_model' not in st.session_state:
    st.session_state.previous_vision_model = st.session_state.selected_vision_model
if 'uploaded_docs' not in st.session_state:
    st.session_state.uploaded_docs = []
if 'uploaded_diagrams' not in st.session_state:
    st.session_state.uploaded_diagrams = []

# Initialize agent on first run for this session
if 'agent_initialized' not in st.session_state:
    logger.info(f"First run - initializing agent for session {st.session_state.session_id}")
    with st.spinner(f"Initializing AI Agent for {authz.username}..."):
        try:
            logger.info("Calling agent_service.get_agent_for_session()...")
            run_async(agent_service.get_agent_for_session(
                session_id=st.session_state.session_id,
                authz=authz,
                main_model=st.session_state.selected_model,
                subagent_model=st.session_state.selected_subagent_model,
                rag_llm=st.session_state.selected_rag_llm,
                rag_embedding=st.session_state.selected_rag_embedding,
            ))
            agent_service.set_session_models(
                st.session_state.session_id,
                main_model=st.session_state.selected_model,
                subagent_model=st.session_state.selected_subagent_model,
            )
            st.session_state.agent_initialized = True
            logger.info("Agent initialized successfully for session!")
        except Exception as e:
            logger.error(f"Failed to initialize agent: {str(e)}", exc_info=True)
            st.error(f"Failed to initialize agent: {str(e)}")
            st.stop()
else:
    logger.info("Agent already initialized")

# Start voice WebSocket server (daemon — only runs once per process)
start_voice_server(agent_service)

# Start Automata background scheduler (daemon — only runs once per process)
start_automata_manager(agent_service)
if 'show_new_task_dialog' not in st.session_state:
    st.session_state.show_new_task_dialog = False
if 'voice_helper' not in st.session_state:
    st.session_state.voice_helper = None
if 'voice_thread' not in st.session_state:
    st.session_state.voice_thread = None
# Automata: tracks NLP-parsed values for the add-task form
if 'automata_nlp_input' not in st.session_state:
    st.session_state.automata_nlp_input = ""
# Router settings (Phase 4)
if 'router_enabled' not in st.session_state:
    st.session_state.router_enabled = False
if 'routing_bias' not in st.session_state:
    st.session_state.routing_bias = "balanced"
if 'intelligent_analyzer' not in st.session_state:
    st.session_state.intelligent_analyzer = False
if 'analyzer_strategy' not in st.session_state:
    st.session_state.analyzer_strategy = "existing_heuristic"
if 'analyzer_model' not in st.session_state:
    st.session_state.analyzer_model = ""
if 'intelligent_evaluator' not in st.session_state:
    st.session_state.intelligent_evaluator = False
if 'evaluator_model' not in st.session_state:
    st.session_state.evaluator_model = ""
if 'history_feedback' not in st.session_state:
    st.session_state.history_feedback = False
if 'custom_prompt_mode' not in st.session_state:
    st.session_state.custom_prompt_mode = "Default"
if 'custom_prompt_text' not in st.session_state:
    st.session_state.custom_prompt_text = ""


# Session Management Functions
@st.dialog("Save Session before New Task")
def save_before_new_task():
    st.write("Would you like to save your current session before starting a new one?")
    
    # Auto-generate name from first message if possible
    history = agent_service.get_session_history(st.session_state.session_id)
    suggested_name = ""
    if history:
        for msg in history:
            if msg['role'] == 'user':
                suggested_name = msg['content'][:30] + "..." if len(msg['content']) > 30 else msg['content']
                break
    
    session_title = st.text_input("Session Name", value=suggested_name or "New Session")
    
    col1, col2, col3 = st.columns(3)
    with col1:
        if st.button("💾 Save & New", width="stretch"):
            # Update metadata with title
            agent_service.session_manager.update_session_metadata(
                st.session_state.session_id, 
                {'title': session_title}
            )
            # No need to manually save, auto-save should have handled message content, 
            # but we update metadata title specifically here.
            
            # Start new task
            agent_service.clear_session(st.session_state.session_id)
            st.session_state.session_id = str(uuid.uuid4())
            st.session_state.uploaded_docs = []
            st.session_state.uploaded_diagrams = []
            st.rerun()
            
    with col2:
        if st.button("🗑️ Discard & New", width="stretch"):
            # Delete from disk and memory
            run_async(agent_service.delete_saved_session(st.session_state.session_id))
            st.session_state.session_id = str(uuid.uuid4())
            st.session_state.uploaded_docs = []
            st.session_state.uploaded_diagrams = []
            st.rerun()
            
    with col3:
        if st.button("✖️ Cancel", width="stretch"):
            st.rerun()

@st.dialog("Skill Editor", width="large")
def add_skill_dialog(existing_name=None, existing_content="", existing_skill_dir=None):
    active_authz = st.session_state.get("authz")
    from rbac.ownership import can_create_skill, can_edit_skill, get_skill_owner
    from utils.skill_importer import (
        load_skill_from_local_path,
        load_skill_from_uploaded_file,
        download_skill_from_url,
        save_skill_package,
        parse_skill_markdown,
    )

    # Parse existing content
    frontmatter = {}
    markdown_body = ""
    if existing_content:
        if existing_content.startswith("---\n") or existing_content.startswith("---\r\n"):
            parts = existing_content.split("---", 2)
            if len(parts) >= 3:
                try:
                    frontmatter = yaml.safe_load(parts[1]) or {}
                    markdown_body = parts[2].lstrip("\r\n")
                except Exception as e:
                    st.error(f"Error parsing frontmatter: {e}")
                    markdown_body = existing_content
            else:
                markdown_body = existing_content
        else:
            markdown_body = existing_content

    # Check permission upfront
    target_skill_dir = Path(existing_skill_dir) if existing_skill_dir else ((SKILLS_DIR / existing_name) if existing_name else None)
    if existing_name and target_skill_dir:
        if not can_edit_skill(target_skill_dir, frontmatter.get("metadata", {}), active_authz, system_skills_dir=DEFAULT_SKILLS_DIR):
            st.error("⛔ Access Denied: You do not have permission to edit this skill.")
            st.stop()
    elif not existing_name:
        if not can_create_skill(active_authz):
            st.error("⛔ Access Denied: Your role does not have permission to create skills.")
            st.stop()

    if not existing_name:
        st.write("Create a new skill or load an existing specification conforming to AgentSkills.io.")
        mode = st.radio(
            "Addition Method",
            ["✍️ Create Manually", "💻 Upload from Local Machine", "🌐 Download from Link / URL"],
            horizontal=True,
            key="skill_add_method",
        )

        if mode == "💻 Upload from Local Machine":
            st.caption("Upload a `SKILL.md` file or a `.zip` archive of a skill directory from your local computer.")
            uploaded_skill = st.file_uploader(
                "Choose file from local machine (SKILL.md, .md, or .zip)",
                type=["md", "zip", "txt"],
                key="local_machine_skill_uploader",
                help="Select a SKILL.md file or a .zip archive containing your skill folder from your local machine.",
            )
            if uploaded_skill is not None:
                # Check if this file has already been loaded into draft
                last_loaded = st.session_state.get("_skill_last_uploaded_file")
                if last_loaded != uploaded_skill.name:
                    try:
                        data = load_skill_from_uploaded_file(uploaded_skill)
                        st.session_state["_skill_loaded_draft"] = data
                        st.session_state["_skill_last_uploaded_file"] = uploaded_skill.name
                        st.success(f"✓ Loaded from local machine: '{data['name']}' ({uploaded_skill.name})")
                    except Exception as e:
                        st.error(f"Failed to load uploaded file: {e}")

        elif mode == "🌐 Download from Link / URL":
            st.caption("Download from a raw SKILL.md link, GitHub URL, or a .zip package.")
            c_url, c_btn = st.columns([4, 1])
            with c_url:
                url_input = st.text_input(
                    "Skill URL",
                    placeholder="e.g. https://raw.githubusercontent.com/.../SKILL.md or https://example.com/skill.zip",
                    key="skill_import_url",
                )
            with c_btn:
                st.write("")
                st.write("")
                if st.button("⬇️ Download", width="stretch", key="btn_download_url_skill"):
                    if not url_input.strip():
                        st.warning("Please enter a URL.")
                    else:
                        with st.spinner("Downloading skill..."):
                            try:
                                data = download_skill_from_url(url_input)
                                st.session_state["_skill_loaded_draft"] = data
                                st.success(f"Downloaded skill: '{data['name']}'")
                            except Exception as e:
                                st.error(f"Download failed: {e}")
        st.markdown("---")

    loaded_draft = st.session_state.get("_skill_loaded_draft") if not existing_name else None

    # Default values from frontmatter or imported draft
    if loaded_draft:
        init_name = loaded_draft.get("name", "")
        desc_val = loaded_draft.get("description", "")
        license_val = loaded_draft.get("license", "")
        comp_val = loaded_draft.get("compatibility", "")
        tools_val = loaded_draft.get("allowed_tools", "")
        meta = loaded_draft.get("metadata", {})
        author_val = loaded_draft.get("author", "")
        version_val = loaded_draft.get("version", "1.0.0")
        markdown_body = loaded_draft.get("body", "")
        source_dir = loaded_draft.get("source_dir")
    else:
        init_name = existing_name if existing_name else ""
        desc_val = frontmatter.get("description", "")
        license_val = frontmatter.get("license", "")
        comp_val = frontmatter.get("compatibility", "")
        tools_val = frontmatter.get("allowed-tools", "")
        meta = frontmatter.get("metadata", {})
        author_val = meta.get("author", "")
        version_val = meta.get("version", "1.0.0")
        source_dir = None

    skill_name = st.text_input(
        "Skill Name *",
        value=init_name,
        disabled=bool(existing_name),
        help="This will be the folder name, e.g. network-facts",
    )
    description = st.text_area("Description *", value=desc_val, help="Short description of the skill")

    col1, col2 = st.columns(2)
    with col1:
        author = st.text_input("Author", value=author_val)
        license_input = st.text_input("License", value=license_val)
    with col2:
        version = st.text_input("Version", value=version_val)
        allowed_tools = st.text_input("Allowed Tools", value=tools_val)

    compatibility = st.text_area("Compatibility", value=comp_val)
    skill_content = st.text_area("Markdown Body *", value=markdown_body, height=400, help="Markdown content")

    if st.button("Save Skill", width="stretch", key="btn_save_skill_dialog"):
        if not skill_name or not description or not skill_content:
            st.error("Name, Description, and Markdown Body are mandatory fields.")
        else:
            # Determine owner (defaulting missing owner to 'admin')
            current_user = active_authz.username if active_authz else "admin"
            # Imported ownership is untrusted. New skills always belong to the
            # authenticated creator; edits preserve the server-loaded owner.
            existing_owner = meta.get("owner")
            skill_owner = (existing_owner or "admin") if existing_name else current_user

            # Reconstruct frontmatter
            new_frontmatter = {
                "name": skill_name,
                "description": description,
            }
            if license_input:
                new_frontmatter["license"] = license_input
            if compatibility:
                new_frontmatter["compatibility"] = compatibility

            new_meta = meta.copy() if meta else {}
            if author:
                new_meta["author"] = author
            if version:
                new_meta["version"] = version

            new_meta["owner"] = skill_owner
            new_meta["last-updated"] = datetime.now().strftime("%Y-%m-%d")

            new_frontmatter["metadata"] = new_meta

            if allowed_tools:
                new_frontmatter["allowed-tools"] = allowed_tools

            save_skill_package(
                target_skills_dir=SKILLS_DIR,
                skill_name=skill_name,
                frontmatter_dict=new_frontmatter,
                markdown_body=skill_content,
                source_dir=source_dir,
            )
            st.session_state.pop("_skill_loaded_draft", None)
            st.success(f"Skill '{skill_name}' saved successfully!")
            time.sleep(1)
            st.rerun()

@st.dialog("Subagent Editor")
def add_subagent_dialog(existing_data=None, is_builtin=False):
    st.write("Create or edit a subagent")
    
    active_authz = st.session_state.get("authz")
    from rbac.ownership import can_create_resources, can_edit_subagent, get_subagent_owner

    if existing_data:
        if not can_edit_subagent(existing_data, is_builtin, active_authz):
            st.error("⛔ Access Denied: You do not have permission to edit this subagent.")
            st.stop()
    else:
        if not can_create_resources(active_authz):
            st.error("⛔ Access Denied: Your role does not have permission to create subagents.")
            st.stop()
        existing_data = {}
        
    agent_name = st.text_input("Name", value=existing_data.get("name", ""), disabled=bool(existing_data.get("name")), help="e.g. finitech_agent")
    description = st.text_area("Description", value=existing_data.get("description", ""))
    system_prompt = st.text_area("System Prompt", value=existing_data.get("system_prompt", ""))
    
    col1, col2 = st.columns(2)
    with col1:
        available_models = agent_service.get_available_models()
        default_model = existing_data.get("model", available_models[0] if available_models else "")
        model_index = available_models.index(default_model) if default_model in available_models else 0
        model = st.selectbox("Model", options=available_models, index=model_index)
    with col2:
        enabled = st.toggle("Enabled", value=existing_data.get("enabled", False))
        
    tool_filter = existing_data.get("tool_filter", {})
    tool_prefixes = st.text_input("Tool Filter Prefixes (comma separated)", value=",".join(tool_filter.get("prefixes", [])))
    tool_names = st.text_input("Tool Filter Names (comma separated)", value=",".join(tool_filter.get("names", [])))
    tool_categories = st.text_input("Tool Filter Categories (comma separated)", value=",".join(tool_filter.get("categories", [])))
    
    include_tools = st.text_input("Include Tools (comma separated)", value=",".join(existing_data.get("include_tools", [])))
    skills = st.text_input("Skills (comma separated)", value=",".join(existing_data.get("skills", [])))
    
    if st.button("Save Subagent", width="stretch"):
        if agent_name:
            current_user = active_authz.username if active_authz else "admin"
            existing_owner = existing_data.get("owner")
            sa_owner = existing_owner if existing_owner else (current_user if not existing_data.get("name") else "admin")

            subagent_data = {
                "name": agent_name,
                "owner": sa_owner,
                "description": description,
                "system_prompt": system_prompt,
                "tool_filter": {
                    "prefixes": [x.strip() for x in tool_prefixes.split(",")] if tool_prefixes.strip() else [],
                    "names": [x.strip() for x in tool_names.split(",")] if tool_names.strip() else [],
                    "categories": [x.strip() for x in tool_categories.split(",")] if tool_categories.strip() else []
                },
                "include_tools": [x.strip() for x in include_tools.split(",")] if include_tools.strip() else [],
                "skills": [x.strip() for x in skills.split(",")] if skills.strip() else [],
                "model": model,
                "enabled": enabled
            }
            
            subagent_path = SUBAGENTS_DIR / agent_name
            subagent_path.mkdir(parents=True, exist_ok=True)
            with open(subagent_path / 'agent.json', 'w') as f:
                json.dump(subagent_data, f, indent=2)
                
            st.success(f"Subagent '{agent_name}' saved successfully!")
            time.sleep(1)
            st.rerun()
        else:
            st.error("Name is required.")

@st.dialog("Model Registry Editor", width="large")
def add_model_dialog(prefill: dict = None):
    """
    Full-width modal for creating or editing a model registry entry.
    prefill: if set, pre-populate all fields (used for editing a user model).
    """
    is_edit = prefill is not None
    st.caption("Entries are saved to ~/.net-deepagent/net-agent/config/model_registry.yaml")

    tab_id, tab_cost, tab_caps, tab_adv = st.tabs([
        "🏷️ Identity", "💰 Context & Cost", "🧠 Capabilities", "⚙️ Advanced"
    ])

    provider_options = ["openai", "anthropic", "google_genai", "xai", "deepseek", "custom"]
    current_provider = prefill.get("provider", "openai") if prefill else "openai"
    provider_idx = provider_options.index(current_provider) if current_provider in provider_options else 0
    
    tier_options = ["fast", "medium", "heavy"]
    current_tier = prefill.get("tier", "fast") if prefill else "fast"
    tier_idx = tier_options.index(current_tier) if current_tier in tier_options else 0
    
    reasoning_options = ["null", "low", "medium", "high"]
    current_re = prefill.get("reasoning_effort") if prefill else "null"
    if current_re is None:
        current_re = "null"
    re_idx = reasoning_options.index(current_re) if current_re in reasoning_options else 0

    with st.form("model_registry_form", clear_on_submit=True):
        with tab_id:
            registry_key = st.text_input("Registry Key *",
                value=prefill.get("name", "") if prefill else "",
                disabled=is_edit,
                placeholder="e.g. my-gpt-4o",
                help="Unique routing key. Lowercase-hyphenated. Immutable after creation.")
            display_name = st.text_input("Display Name *",
                value=prefill.get("display_name", "") if prefill else "",
                placeholder="e.g. My GPT-4o")
            col1, col2 = st.columns(2)
            with col1:
                provider = st.selectbox("Provider *", options=provider_options, index=provider_idx)
            with col2:
                api_model_name = st.text_input("API Model Name *",
                    value=prefill.get("api_model_name", "") if prefill else "",
                    placeholder="e.g. gpt-4o",
                    help="Exact string sent to the provider API.")
            col3, col4 = st.columns(2)
            with col3:
                tier = st.radio("Tier *", tier_options, index=tier_idx, horizontal=True)
            with col4:
                credential_key = st.text_input("Credential Key (env var) *",
                    value=prefill.get("credential_key", "") if prefill else "",
                    placeholder="e.g. OPENAI_KEY")

        with tab_cost:
            context_window = st.number_input("Context Window (tokens)",
                min_value=1000, max_value=10_000_000, step=1000,
                value=prefill.get("context_window_tokens", 128000) if prefill else 128000)
            
            cost = prefill.get("cost", {}) if prefill else {}
            # Handle ModelCost dataclass if passed as live object
            if hasattr(cost, "input_per_1m_tokens"):
                input_val = float(cost.input_per_1m_tokens)
                output_val = float(cost.output_per_1m_tokens)
            else:
                input_val = float(cost.get("input_per_1m_tokens", 1.0))
                output_val = float(cost.get("output_per_1m_tokens", 3.0))

            col1, col2, col3 = st.columns(3)
            with col1:
                input_cost = st.number_input("Input Cost ($/1M tokens)",
                    min_value=0.0, step=0.001, format="%.4f", value=input_val)
            with col2:
                output_cost = st.number_input("Output Cost ($/1M tokens)",
                    min_value=0.0, step=0.001, format="%.4f", value=output_val)
            with col3:
                # Our schema has ttft nested under latency if we use it, but ModelRegistry ModelEntry 
                # doesn't store latency natively yet in workerxy schema, default to 800
                ttft = st.number_input("Typical TTFT (ms)", min_value=50, max_value=30000, step=50, value=800)

        with tab_caps:
            st.caption("Score each capability 0 (none) → 10 (state-of-the-art).")
            caps = prefill.get("capabilities", {}) if prefill else {}
            # Handle ModelCapabilities dataclass if passed as live object
            if hasattr(caps, "reasoning"):
                reasoning_val = int(caps.reasoning)
                coding_val = int(caps.coding)
                domain_val = int(caps.domain_knowledge)
                ctx_val = int(caps.context_window)
                tool_val = int(caps.tool_use)
                struct_val = int(caps.structured_output)
                multi_val = int(caps.multi_step)
            else:
                reasoning_val = int(caps.get("reasoning", 5))
                coding_val = int(caps.get("coding", 5))
                domain_val = int(caps.get("domain_knowledge", 5))
                ctx_val = int(caps.get("context_window", 5))
                tool_val = int(caps.get("tool_use", 7))
                struct_val = int(caps.get("structured_output", 7))
                multi_val = int(caps.get("multi_step", 5))

            col1, col2 = st.columns(2)
            with col1:
                reasoning     = st.slider("Reasoning",       0, 10, reasoning_val)
                coding        = st.slider("Coding",           0, 10, coding_val)
                domain        = st.slider("Domain Knowledge", 0, 10, domain_val)
                ctx_score     = st.slider("Context Window Score", 0, 10, ctx_val)
            with col2:
                tool_use      = st.slider("Tool Use",         0, 10, tool_val)
                struct_out    = st.slider("Structured Output",0, 10, struct_val)
                multi_step    = st.slider("Multi-Step",       0, 10, multi_val)

        with tab_adv:
            use_responses_api = st.toggle("Use Responses API",
                value=prefill.get("use_responses_api", False) if prefill else False,
                help="OpenAI Responses API mode (o-series).")
            reasoning_effort = st.selectbox("Reasoning Effort",
                options=reasoning_options,
                index=re_idx
            )
            tags_raw = st.text_input("Tags (comma-separated)",
                value=", ".join(prefill.get("tags", [])) if prefill else "",
                placeholder="e.g. fast,cheap,tool-use")
            
        st.divider()
        col_save, col_cancel = st.columns([1, 4])
        with col_save:
            save_submitted = st.form_submit_button("💾 Save Model", type="primary", use_container_width=True)
            
    if save_submitted:
        if not registry_key.strip() or not api_model_name.strip():
            st.error("Registry Key and API Model Name are required.")
        else:
            try:
                from utils.model_registry import ModelRegistry
                _reg = ModelRegistry.get_instance()
                entry_dict = {
                    "display_name": display_name or registry_key,
                    "provider": provider,
                    "api_model_name": api_model_name.strip(),
                    "tier": tier,
                    "credential_key": credential_key.strip(),
                    "context_window_tokens": int(context_window),
                    "cost": {
                        "input_per_1m_tokens": float(input_cost),
                        "output_per_1m_tokens": float(output_cost),
                    },
                    "capabilities": {
                        "reasoning": reasoning,
                        "coding": coding,
                        "domain_knowledge": domain,
                        "context_window": ctx_score,
                        "tool_use": tool_use,
                        "structured_output": struct_out,
                        "multi_step": multi_step,
                    },
                    "use_responses_api": use_responses_api,
                    "reasoning_effort": None if reasoning_effort == "null" else reasoning_effort,
                    "tags": [t.strip() for t in tags_raw.split(",") if t.strip()],
                }
                _reg.add_user_model(registry_key.strip(), entry_dict)
                st.success(f"✅ Model '{registry_key.strip()}' saved to user registry.")
                st.rerun()
            except Exception as e:
                st.error(f"Failed to save model: {str(e)}")


# Sidebar
with st.sidebar:
    st.title("🤖 Network AI Assistant")
    
    # User identity badge for multi-user mode
    active_authz = st.session_state.get("authz")
    if active_authz:
        roles_str = ", ".join(active_authz.roles) if active_authz.roles else "viewer"
        badge_icon = "🔑 Admin" if active_authz.is_admin else f"👤 {active_authz.username} (`{roles_str}`)"
        st.info(f"Logged in as: **{badge_icon}**")
        if st.session_state.get("multi_user_mode", False):
            if st.button("🚪 Log Out", key="sidebar_logout_btn", use_container_width=True):
                # Clear all user-bound session state
                st.session_state.pop("authz", None)
                st.session_state.pop("username", None)
                st.session_state.pop("sso_state", None)
                st.session_state.pop("agent_initialized", None)
                st.session_state.pop("session_id", None)
                st.query_params.clear()
                st.rerun()

    st.markdown("---")

    # Model selection
    st.subheader("⚙️ Model Selection")
    CUSTOM_OPTION = "--- Enter Custom Model ---"
    base_models = agent_service.get_available_models()
    available_models = [CUSTOM_OPTION] + base_models
    
    # Disable model selectors when proxy OR dynamic router is in control
    _model_selector_disabled = st.session_state.proxy_enabled or st.session_state.router_enabled
    
    main_idx = available_models.index(st.session_state.previous_main_model) if st.session_state.previous_main_model in base_models else 0
    if main_idx == 0 and not st.session_state.previous_main_model:
        main_idx = 1 if len(base_models) > 0 else 0
    
    main_selection = st.selectbox(
        "Main Model",
        options=available_models,
        index=main_idx,
        help="Select the AI model to use for main agent",
        disabled=_model_selector_disabled
    )
    
    if main_selection == CUSTOM_OPTION:
        std_selected_model = st.text_input(
            "Custom Main Model Name",
            value=st.session_state.previous_main_model if st.session_state.previous_main_model not in base_models else "",
            placeholder="e.g. cerebras_my-custom-model",
            disabled=_model_selector_disabled
        )
    else:
        std_selected_model = main_selection
        
    sub_idx = available_models.index(st.session_state.previous_subagent_model) if st.session_state.previous_subagent_model in base_models else 0
    if sub_idx == 0 and not st.session_state.previous_subagent_model:
        sub_idx = 1 if len(base_models) > 0 else 0
        
    sub_selection = st.selectbox(
        "Subagent Model",
        options=available_models,
        index=sub_idx,
        help="Select the AI model to use for subagents (e.g. browser agent)",
        disabled=_model_selector_disabled
    )
    
    if sub_selection == CUSTOM_OPTION:
        std_selected_subagent = st.text_input(
            "Custom Subagent Model Name",
            value=st.session_state.previous_subagent_model if st.session_state.previous_subagent_model not in base_models else "",
            placeholder="e.g. cerebras_my-custom-model",
            disabled=_model_selector_disabled
        )
    else:
        std_selected_subagent = sub_selection

    # RAG / Document Interpretor LLM selection
    rag_idx = available_models.index(st.session_state.previous_rag_llm) if st.session_state.previous_rag_llm in base_models else 0
    if rag_idx == 0 and not st.session_state.previous_rag_llm:
        rag_idx = 1 if len(base_models) > 0 else 0

    rag_selection = st.selectbox(
        "RAG / Document Interpretor Model",
        options=available_models,
        index=rag_idx,
        help="Select the AI model used by design_interpretor to extract data from PDF & Word documents",
        disabled=_model_selector_disabled
    )

    if rag_selection == CUSTOM_OPTION:
        std_selected_rag = st.text_input(
            "Custom RAG Model Name",
            value=st.session_state.previous_rag_llm if st.session_state.previous_rag_llm not in base_models else "",
            placeholder="e.g. claude-sonnet-4-5-20250929",
            disabled=_model_selector_disabled
        )
    else:
        std_selected_rag = rag_selection

    # Vision / Diagram Model selection
    vision_models = agent_service.get_vision_models()
    available_vision_models = [CUSTOM_OPTION] + vision_models
    default_vision = st.session_state.previous_vision_model
    vision_idx = available_vision_models.index(default_vision) if default_vision in vision_models else (1 if len(vision_models) > 0 else 0)

    vision_selection = st.selectbox(
        "Vision / Diagram Model",
        options=available_vision_models,
        index=vision_idx,
        help="Select the multimodal AI model used for network diagram reading and visual interpretation",
        disabled=_model_selector_disabled
    )

    if vision_selection == CUSTOM_OPTION:
        std_selected_vision = st.text_input(
            "Custom Vision Model Name",
            value=default_vision if default_vision not in vision_models else "",
            placeholder="e.g. gemini-3.5-flash, deepseek-v4-flash-vision",
            disabled=_model_selector_disabled
        )
    else:
        std_selected_vision = vision_selection

    # RAG Embedding Model selection
    EMBEDDING_CUSTOM = "--- Enter Custom Embedding Model ---"
    base_embeddings = [
        "text-embedding-3-small",
        "text-embedding-3-large",
        "models/embedding-001",
        "models/text-embedding-004",
        "text-embedding-ada-002",
    ]
    available_embeddings = [EMBEDDING_CUSTOM] + base_embeddings
    emb_idx = available_embeddings.index(st.session_state.previous_rag_embedding) if st.session_state.previous_rag_embedding in base_embeddings else 1

    emb_selection = st.selectbox(
        "RAG Embedding Model",
        options=available_embeddings,
        index=emb_idx,
        help="Select the vector embedding model used for document vector storage in ChromaDB",
        disabled=_model_selector_disabled
    )

    if emb_selection == EMBEDDING_CUSTOM:
        std_selected_emb = st.text_input(
            "Custom Embedding Model Name",
            value=st.session_state.previous_rag_embedding if st.session_state.previous_rag_embedding not in base_embeddings else "",
            placeholder="e.g. text-embedding-3-small",
            disabled=_model_selector_disabled
        )
    else:
        std_selected_emb = emb_selection
    
    if st.session_state.router_enabled:
        st.caption("🤖 Model selection is managed by the Dynamic Router.")
    
    st.divider()
    st.caption("🔀 LLM Proxy / Gateway")
    
    proxy_enabled = st.toggle("Enable LLM Proxy / Gateway", value=st.session_state.proxy_enabled, key="proxy_enabled_toggle")
    
    if proxy_enabled:
        proxy_main_model_name = st.text_input(
            "Main Proxy Model Name",
            value=st.session_state.proxy_main_model_name,
            placeholder="e.g. gpt-4o",
            help="Downstream main model name to route via the LLM proxy.",
        )
        
        proxy_subagent_model_name = st.text_input(
            "Subagent Proxy Model Name",
            value=st.session_state.proxy_subagent_model_name,
            placeholder="e.g. claude-3-5-sonnet",
            help="Downstream subagent model name to route via the LLM proxy.",
        )
        
        proxy_base_url = st.text_input(
            "Proxy Base URL",
            value=st.session_state.proxy_base_url or "",
            placeholder="https://api.portkey.ai/v1",
            help="Base URL of your LLM proxy/gateway.",
        )
        
        proxy_no_verify = st.checkbox(
            "Disable SSL Verification",
            value=st.session_state.proxy_no_verify,
            help="Disable SSL cert verification. Use for proxies with self-signed certs.",
        )
    else:
        proxy_main_model_name = st.session_state.proxy_main_model_name
        proxy_subagent_model_name = st.session_state.proxy_subagent_model_name
        proxy_base_url = st.session_state.proxy_base_url
        proxy_no_verify = st.session_state.proxy_no_verify

    models_changed = False
    
    if proxy_enabled != st.session_state.proxy_enabled:
        st.session_state.proxy_enabled = proxy_enabled
        models_changed = True
        
    if std_selected_model != st.session_state.previous_main_model:
        st.session_state.previous_main_model = std_selected_model
        if not proxy_enabled:
            models_changed = True
            
    if std_selected_subagent != st.session_state.previous_subagent_model:
        st.session_state.previous_subagent_model = std_selected_subagent
        if not proxy_enabled:
            models_changed = True

    if std_selected_rag != st.session_state.previous_rag_llm:
        st.session_state.previous_rag_llm = std_selected_rag
        st.session_state.selected_rag_llm = std_selected_rag
        os.environ["RAG_LLM"] = std_selected_rag
        models_changed = True

    if std_selected_vision != st.session_state.previous_vision_model:
        st.session_state.previous_vision_model = std_selected_vision
        st.session_state.selected_vision_model = std_selected_vision
        os.environ["VISION_MODEL"] = std_selected_vision

    if std_selected_emb != st.session_state.previous_rag_embedding:
        st.session_state.previous_rag_embedding = std_selected_emb
        st.session_state.selected_rag_embedding = std_selected_emb
        os.environ["RAG_EMBEDDING"] = std_selected_emb
        models_changed = True

    if proxy_enabled:
        if proxy_main_model_name != st.session_state.proxy_main_model_name:
            st.session_state.proxy_main_model_name = proxy_main_model_name
            models_changed = True
            
        if proxy_subagent_model_name != st.session_state.proxy_subagent_model_name:
            st.session_state.proxy_subagent_model_name = proxy_subagent_model_name
            models_changed = True
            
        if proxy_base_url != (st.session_state.proxy_base_url or ''):
            st.session_state.proxy_base_url = proxy_base_url
            models_changed = True
    
        if proxy_no_verify != st.session_state.proxy_no_verify:
            st.session_state.proxy_no_verify = proxy_no_verify
            models_changed = True

    if proxy_enabled:
        final_main_model = f"proxied-{proxy_main_model_name.strip()}" if proxy_main_model_name else st.session_state.previous_main_model
        final_subagent_model = f"proxied-{proxy_subagent_model_name.strip()}" if proxy_subagent_model_name else st.session_state.previous_subagent_model
    else:
        final_main_model = st.session_state.previous_main_model
        final_subagent_model = st.session_state.previous_subagent_model

    if final_main_model != st.session_state.selected_model:
        st.session_state.selected_model = final_main_model
        models_changed = True
        
    if final_subagent_model != st.session_state.selected_subagent_model:
        st.session_state.selected_subagent_model = final_subagent_model
        models_changed = True

    if proxy_enabled and (proxy_main_model_name or proxy_subagent_model_name):
        st.caption(f"Active Main: `{final_main_model}`")
        st.caption(f"Active Subagent: `{final_subagent_model}`")
        
    if models_changed:
        with st.spinner("Re-initializing agent with new models..."):
            try:
                run_async(agent_service.get_agent_for_session(
                    session_id=st.session_state.session_id,
                    authz=st.session_state.get("authz"),
                    main_model=st.session_state.selected_model,
                    subagent_model=st.session_state.selected_subagent_model,
                    rag_llm=st.session_state.selected_rag_llm,
                    rag_embedding=st.session_state.selected_rag_embedding,
                    llm_proxy_base_url=st.session_state.proxy_base_url if st.session_state.proxy_enabled else None,
                    llm_proxy_ssl_verify=False if (st.session_state.proxy_enabled and st.session_state.proxy_no_verify) else None,
                    force_reload=True,
                ))
                agent_service.set_session_models(
                    st.session_state.session_id,
                    main_model=st.session_state.selected_model,
                    subagent_model=st.session_state.selected_subagent_model,
                )
                st.success("Agent models updated!")
            except Exception as e:
                st.error(f"Failed to update models: {str(e)}")
    st.markdown("---")

    st.subheader("📝 System Prompt")
    
    from utils.custom_prompt_loader import load_custom_prompt, save_custom_prompt, prompt_exists
    from prompts import network_activity_planner_agent_template

    prompt_mode = st.selectbox(
        "Main Agent System Prompt",
        options=["Default", "Custom"],
        index=0 if st.session_state.custom_prompt_mode == "Default" else 1,
        help="Select built-in system prompt or custom prompt from ~/.net-deepagent/net-agent/prompts/main_agent.md"
    )

    if prompt_mode != st.session_state.custom_prompt_mode:
        st.session_state.custom_prompt_mode = prompt_mode
        if prompt_mode == "Default":
            with st.spinner("Re-initializing agent with Default System Prompt..."):
                try:
                    run_async(agent_service.get_agent_for_session(
                        session_id=st.session_state.session_id,
                        authz=st.session_state.get("authz"),
                        custom_system_prompt=None,
                        main_model=st.session_state.selected_model,
                        subagent_model=st.session_state.selected_subagent_model,
                        llm_proxy_base_url=st.session_state.proxy_base_url if st.session_state.proxy_enabled else None,
                        llm_proxy_ssl_verify=False if (st.session_state.proxy_enabled and st.session_state.proxy_no_verify) else None,
                        force_reload=True,
                    ))
                    st.success("Reverted to Default System Prompt!")
                except Exception as e:
                    st.error(f"Failed to reset prompt: {str(e)}")
            st.rerun()

    if prompt_mode == "Custom":
        file_on_disk = prompt_exists()
        if not file_on_disk:
            st.caption("ℹ️ `main_agent.md` not found on disk. Showing default template as starting point below. Click Save to create your custom file.")
            if not st.session_state.custom_prompt_text:
                st.session_state.custom_prompt_text = network_activity_planner_agent_template
        else:
            st.caption("📄 Loaded from `~/.net-deepagent/net-agent/prompts/main_agent.md`")
            if not st.session_state.custom_prompt_text:
                st.session_state.custom_prompt_text = load_custom_prompt() or network_activity_planner_agent_template

        edited_prompt = st.text_area(
            "System Prompt Content",
            value=st.session_state.custom_prompt_text,
            height=250,
            key="custom_prompt_editor",
            help="Edit the system prompt for the main agent."
        )
        st.session_state.custom_prompt_text = edited_prompt

        col_save, col_apply = st.columns(2)
        with col_save:
            if st.button("💾 Save", use_container_width=True):
                try:
                    save_custom_prompt(edited_prompt)
                    st.success("Saved!")
                except Exception as e:
                    st.error(f"Save failed: {e}")
        with col_apply:
            if st.button("🔄 Apply", use_container_width=True, type="primary"):
                with st.spinner("Re-initializing agent with Custom System Prompt..."):
                    try:
                        run_async(agent_service.get_agent_for_session(
                            session_id=st.session_state.session_id,
                            authz=st.session_state.get("authz"),
                            custom_system_prompt=edited_prompt,
                            main_model=st.session_state.selected_model,
                            subagent_model=st.session_state.selected_subagent_model,
                            llm_proxy_base_url=st.session_state.proxy_base_url if st.session_state.proxy_enabled else None,
                            llm_proxy_ssl_verify=False if (st.session_state.proxy_enabled and st.session_state.proxy_no_verify) else None,
                            force_reload=True,
                        ))
                        st.success("Applied Custom System Prompt!")
                    except Exception as e:
                        st.error(f"Failed to apply prompt: {str(e)}")

    from monitorability.monitorability_config import monitorability_enabled, set_monitorability_enabled
    monitoring_on = st.toggle(
        "📊 Monitorability",
        value=monitorability_enabled(),
        help="Record task outcomes for accuracy review. Can be disabled when agent is stable."
    )
    if monitoring_on != monitorability_enabled():
        set_monitorability_enabled(monitoring_on)
        st.rerun()

    st.markdown("---")
    st.subheader("🛡️ Tool Call Monitor")
    
    from net_deepagent_cli.middleware_manager import MiddlewareManager
    mw_manager = MiddlewareManager(st.session_state.get("agent_name", "net_deepagent"))
    mw_config = mw_manager.list_all().get("tool_call_monitor", {})
    
    monitor_enabled = st.toggle(
        "Enable Tool Call Monitor",
        value=mw_config.get("enabled", False),
        help="Intercept and check tool calls for safety using a judgement LLM."
    )
    
    current_judge_model = mw_config.get("params", {}).get("judgement_model", "gpt-5.6-terra-medium")
    if monitor_enabled:
        CUSTOM_OPTION = "--- Enter Custom Model ---"
        base_models = agent_service.get_available_models()
        available_models = [CUSTOM_OPTION] + base_models
        
        judge_idx = available_models.index(current_judge_model) if current_judge_model in base_models else 0
        if judge_idx == 0 and not current_judge_model:
            judge_idx = 1 if len(base_models) > 0 else 0
            
        judge_selection = st.selectbox(
            "Judgement Model Name",
            options=available_models,
            index=judge_idx,
            help="Select the AI model used to evaluate tool call safety."
        )
        
        if judge_selection == CUSTOM_OPTION:
            new_judge_model = st.text_input(
                "Custom Judgement Model Name",
                value=current_judge_model if current_judge_model not in base_models else "",
                placeholder="e.g. cerebras_llama-3.3-70b"
            )
        else:
            new_judge_model = judge_selection
    else:
        new_judge_model = current_judge_model
        
    if monitor_enabled != mw_config.get("enabled", False) or new_judge_model != current_judge_model:
        mw_manager.toggle_middleware("tool_call_monitor", monitor_enabled)
        if monitor_enabled and new_judge_model != current_judge_model:
            mw_manager.update_middleware_params("tool_call_monitor", {"judgement_model": new_judge_model})
            
        with st.spinner("Re-initializing agent with updated middleware..."):
            try:
                run_async(agent_service.get_agent_for_session(
                    session_id=st.session_state.session_id,
                    authz=st.session_state.get("authz"),
                    main_model=st.session_state.selected_model,
                    subagent_model=st.session_state.selected_subagent_model,
                    llm_proxy_base_url=st.session_state.proxy_base_url if st.session_state.proxy_enabled else None,
                    llm_proxy_ssl_verify=False if (st.session_state.proxy_enabled and st.session_state.proxy_no_verify) else None,
                    force_reload=True,
                ))
                st.success("Middleware updated!")
            except Exception as e:
                st.error(f"Failed to update middleware: {str(e)}")
        st.rerun()

    st.markdown("---")

    # ── Dynamic Model Router (Phase 4) ───────────────────────────────────────────
    st.subheader("🤖 Dynamic Model Router")

    router_enabled = st.toggle(
        "Enable Dynamic Router",
        value=st.session_state.router_enabled,
        key="router_enabled_toggle",
        help="Replaces static model selection with intelligent per-request routing (Phase 1–3)."
    )

    routing_bias = st.session_state.routing_bias
    intelligent_analyzer = st.session_state.intelligent_analyzer
    analyzer_strategy = st.session_state.analyzer_strategy
    analyzer_model = st.session_state.analyzer_model
    intelligent_evaluator = st.session_state.intelligent_evaluator
    evaluator_model = st.session_state.evaluator_model
    history_feedback = st.session_state.history_feedback

    if router_enabled:
        routing_bias = st.radio(
            "Routing Bias",
            options=["balanced", "fast", "cost", "intelligence", "reliability"],
            index=["balanced", "fast", "cost", "intelligence", "reliability"].index(
                st.session_state.routing_bias if st.session_state.routing_bias in
                ["balanced", "fast", "cost", "intelligence", "reliability"] else "balanced"
            ),
            horizontal=True,
            help="Shifts scoring weights. balanced=default, fast=latency, cost=cheapest, intelligence=most capable."
        )

        st.caption("🧠 Analyzer")
        analyzer_strategy = st.selectbox(
            "Analyzer Strategy",
            options=["existing_heuristic", "existing_llm", "openai_decisions"],
            index=["existing_heuristic", "existing_llm", "openai_decisions"].index(
                st.session_state.analyzer_strategy
            ),
            format_func=lambda value: {
                "existing_heuristic": "Built-in heuristic",
                "existing_llm": "Existing LLM analyzer",
                "openai_decisions": "OpenAI Decisions (gpt-6-luna)",
            }[value],
            help="OpenAI Decisions classifies only; WorkerXY's local policy still selects the final model.",
        )
        intelligent_analyzer = analyzer_strategy == "existing_llm"
        if analyzer_strategy == "openai_decisions":
            st.caption("Request classification data is sent to OpenAI even when the final model uses another provider.")
        if analyzer_strategy == "existing_llm":
            # Get model names from registry
            try:
                from utils.model_registry import ModelRegistry
                _reg = ModelRegistry.get_instance()
                _all_model_names = [m.name for m in _reg.get_all_models()]
            except Exception:
                _all_model_names = agent_service.get_available_models()
            _az_idx = _all_model_names.index(st.session_state.analyzer_model) if st.session_state.analyzer_model in _all_model_names else 0
            analyzer_model = st.selectbox(
                "Analyzer Model",
                options=_all_model_names,
                index=_az_idx,
                help="Override the fast-tier default used for analysis."
            )

        st.caption("🔍 Evaluator")
        intelligent_evaluator = st.toggle(
            "Smart Evaluator (LLM)",
            value=st.session_state.intelligent_evaluator,
            key="intelligent_evaluator_toggle",
            help="Use an LLM to judge response quality instead of keyword heuristics."
        )
        if intelligent_evaluator:
            try:
                from utils.model_registry import ModelRegistry
                _reg = ModelRegistry.get_instance()
                _all_model_names = [m.name for m in _reg.get_all_models()]
            except Exception:
                _all_model_names = agent_service.get_available_models()
            _ev_idx = _all_model_names.index(st.session_state.evaluator_model) if st.session_state.evaluator_model in _all_model_names else 0
            evaluator_model = st.selectbox(
                "Evaluator Model",
                options=_all_model_names,
                index=_ev_idx,
                help="Override the fast-tier default used for evaluation."
            )

        history_feedback = st.toggle(
            "📈 History Feedback",
            value=st.session_state.history_feedback,
            key="history_feedback_toggle",
            help="Penalize models that historically escalate often for a given domain. Persists decisions to ~/.net-deepagent/router_history.db."
        )

    # Detect any router setting change
    router_changed = (
        router_enabled != st.session_state.router_enabled or
        routing_bias != st.session_state.routing_bias or
        intelligent_analyzer != st.session_state.intelligent_analyzer or
        analyzer_strategy != st.session_state.analyzer_strategy or
        analyzer_model != st.session_state.analyzer_model or
        intelligent_evaluator != st.session_state.intelligent_evaluator or
        evaluator_model != st.session_state.evaluator_model or
        history_feedback != st.session_state.history_feedback
    )

    if router_changed:
        st.session_state.router_enabled = router_enabled
        st.session_state.routing_bias = routing_bias
        st.session_state.intelligent_analyzer = intelligent_analyzer
        st.session_state.analyzer_strategy = analyzer_strategy
        st.session_state.analyzer_model = analyzer_model
        st.session_state.intelligent_evaluator = intelligent_evaluator
        st.session_state.evaluator_model = evaluator_model
        st.session_state.history_feedback = history_feedback
        with st.spinner("Re-initializing agent with updated router settings..."):
            try:
                run_async(agent_service.get_agent_for_session(
                    session_id=st.session_state.session_id,
                    authz=st.session_state.get("authz"),
                    main_model=st.session_state.selected_model,
                    subagent_model=st.session_state.selected_subagent_model,
                    llm_proxy_base_url=st.session_state.proxy_base_url if st.session_state.proxy_enabled else None,
                    llm_proxy_ssl_verify=False if (st.session_state.proxy_enabled and st.session_state.proxy_no_verify) else None,
                    router_enabled=router_enabled,
                    routing_bias=routing_bias if routing_bias != "balanced" else None,
                    intelligent_analyzer=intelligent_analyzer,
                    analyzer_strategy=analyzer_strategy,
                    decisions_options={"fallback_strategy": "existing_heuristic"} if analyzer_strategy == "openai_decisions" else None,
                    analyzer_model=analyzer_model or None,
                    intelligent_evaluator=intelligent_evaluator,
                    evaluator_model=evaluator_model or None,
                    history_feedback=history_feedback,
                    force_reload=True,
                ))
                st.success("Router settings updated!")
            except Exception as e:
                st.error(f"Failed to update router: {str(e)}")
        st.rerun()

    st.markdown("---")

    # ── Model Registry (Phase 4) ──────────────────────────────────────────────
    st.subheader("🗄️ Model Registry")
    if st.button("➕ Add Custom Model", use_container_width=True):
        add_model_dialog()

    try:
        from utils.model_registry import ModelRegistry
        _reg = ModelRegistry.get_instance()
        all_entries = _reg.get_all_models()
        
        if all_entries:
            import pandas as pd
            
            rows = [{
                "Key": m.name,
                "Name": m.display_name,
                "Tier": m.tier,
                "Provider": m.provider,
                "Ctx (k)": m.context_window_tokens // 1000,
                "In $/1M": float(m.cost.input_per_1m_tokens),
                "Source": "⭐ user" if m.source == "user" else "built-in",
            } for m in all_entries]
            
            df = pd.DataFrame(rows)
            
            st.data_editor(
                df,
                disabled=True,          
                hide_index=True,
                use_container_width=True,
                column_config={
                    "Tier": st.column_config.SelectboxColumn(options=["fast","medium","heavy"]),
                    "Source": st.column_config.TextColumn(width="small"),
                }
            )
            
            user_models = [m for m in all_entries if m.source == "user"]
            if user_models:
                st.caption("Manage user-defined models:")
                for entry in user_models:
                    col_name, col_edit, col_del = st.columns([3, 1, 1])
                    with col_name:
                        st.caption(f"`{entry.name}`")
                    with col_edit:
                        if st.button("✏️", key=f"edit_{entry.name}", help=f"Edit {entry.name}"):
                            # Pass entry dict representation for prefill
                            add_model_dialog(prefill=entry.__dict__)
                    with col_del:
                        if st.button("🗑️", key=f"del_{entry.name}", help=f"Delete {entry.name}"):
                            try:
                                _reg.delete_user_model(entry.name)
                                st.rerun()
                            except Exception as e:
                                st.error(f"Delete failed: {e}")
        else:
            st.caption("No models loaded.")
    except Exception as e:
        st.warning(f"Could not load model registry: {e}")

    st.markdown("---")

    st.subheader("🎙️ Voice Settings")
    voice_model = st.selectbox(
        "Voice Model",
        options=["gemini", "gpt-live-1", "gpt-realtime-mini", "gpt-realtime-2"],
        format_func=lambda m: {
            "gemini": "Gemini Live (Default)",
            "gpt-live-1": "OpenAI GPT-Live-1 ✨",
            "gpt-realtime-mini": "OpenAI gpt-realtime-mini",
            "gpt-realtime-2": "OpenAI gpt-realtime-2",
        }.get(m, m),
        index=0,
        help="Select the model provider for real-time voice interaction"
    )
    voice_mode = st.selectbox(
        "Voice Mode",
        options=["transcription", "agent_tool"],
        index=0,
        help="Transcription (Default Dictation) vs Agent Tool (Voice asks deep agent)"
    )

    voice_notify = st.toggle(
        "🔔 Voice Notify on Response",
        value=True,
        help="Play an audible chime + spoken announcement when the agent finishes responding",
        key="voice_notify_toggle"
    )

    st.markdown("---")

    # ── Live Voice Interface ──────────────────────────────────────────
    st.subheader("🎤 Live Voice Interface")
    st.caption("Real-time bidirectional voice chat with Live Delegation.")

    has_voice_cap = bool(
        active_authz is None
        or active_authz.is_admin
        or "*" in active_authz.capability_ids
        or "cap_voice" in active_authz.capability_ids
    )

    if not has_voice_cap:
        st.markdown(
            '<button disabled style="width:100%;padding:10px;border-radius:8px;border:none;'
            'background:#4a5568;color:#a0aec0;font-weight:600;font-size:14px;cursor:not-allowed;">'
            '🎙️ Open Voice Interface (Disabled: Requires cap_voice)</button>',
            unsafe_allow_html=True,
        )
        st.caption("⚠️ Voice interface is disabled for accounts without the 'cap_voice' capability.")
    else:
        try:
            _raw_host = st.context.headers.get("host", "localhost")
            _server_host = _raw_host.split(":")[0]
        except Exception:
            _server_host = "localhost"

        from rbac import generate_voice_token
        _voice_token = generate_voice_token(
            username=active_authz.username if active_authz else "local_admin",
            session_id=st.session_state.session_id,
            roles=active_authz.roles if active_authz else ["admin"],
        )
        agent_service.set_session_models(
            st.session_state.session_id,
            main_model=st.session_state.selected_model,
            subagent_model=st.session_state.selected_subagent_model,
        )
        logger.info(
            f"[voice_launch] Streamlit launching Voice Interface: session='{st.session_state.session_id}', "
            f"main_model='{st.session_state.selected_model}', subagent_model='{st.session_state.selected_subagent_model}'"
        )
        voice_url = f"http://{_server_host}:8765?session={st.session_state.session_id}&token={_voice_token}&provider={voice_model}"
        st.markdown(
            f'<a href="{voice_url}" target="_blank" style="text-decoration:none;">'
            '<button style="width:100%;padding:10px;border-radius:8px;border:none;'
            'background:linear-gradient(135deg,#667eea,#764ba2);color:white;'
            'font-weight:600;font-size:14px;cursor:pointer;">'
            '🎙️ Open Voice Interface</button></a>',
            unsafe_allow_html=True,
        )
        st.caption(f"Voice server: {_server_host}:8765 · Session: ...{st.session_state.session_id[-8:]}")

    st.markdown("---")

    # Upload sections
    st.subheader("📁 Upload Documents")
    
    design_doc = st.file_uploader(
        "Design Document",
        type=["pdf", "docx", "txt", "md"],
        help="Upload your design specification document",
        key="doc_uploader"
    )

    if design_doc and design_doc.name not in st.session_state.uploaded_docs:
        with st.spinner(f"Uploading {design_doc.name}..."):
            try:
                result = run_async(agent_service.upload_file(
                    design_doc,
                    design_doc.name,
                    "document",
                    st.session_state.session_id
                ))
                if result['success']:
                    st.success(f"✓ {design_doc.name}")
                    st.session_state.uploaded_docs.append(design_doc.name)
                else:
                    st.error(f"Upload failed: {result['message']}")
            except Exception as e:
                st.error(f"Error uploading: {str(e)}")

    st.markdown("<br>", unsafe_allow_html=True)

    network_diagram = st.file_uploader(
        "Network Diagram",
        type=["png", "jpg", "jpeg", "svg"],
        help="Upload your network architecture diagram",
        key="diagram_uploader"
    )

    if network_diagram and network_diagram.name not in st.session_state.uploaded_diagrams:
        with st.spinner(f"Uploading {network_diagram.name}..."):
            try:
                result = run_async(agent_service.upload_file(
                    network_diagram,
                    network_diagram.name,
                    "diagram",
                    st.session_state.session_id
                ))
                if result['success']:
                    st.success(f"✓ {network_diagram.name}")
                    st.session_state.uploaded_diagrams.append(network_diagram.name)

                    # Display preview
                    st.markdown("#### Preview:")
                    st.image(network_diagram, width=300, caption=network_diagram.name)
                else:
                    st.error(f"Upload failed: {result['message']}")
            except Exception as e:
                st.error(f"Error uploading: {str(e)}")
    
    st.markdown("---")
    
    # Quick stats
    st.subheader("📊 Session Stats")
    messages = agent_service.get_session_history(st.session_state.session_id)
    artifacts = agent_service.get_session_artifacts(st.session_state.session_id)

    col1, col2 = st.columns(2)
    with col1:
        st.metric("Messages", len(messages))
    with col2:
        st.metric("Artifacts", len(artifacts))

    # Router session metrics (Phase 4)
    if st.session_state.router_enabled:
        router_stats = agent_service.get_router_session_stats()
        st.caption("🤖 Router (this session)")
        rcol1, rcol2 = st.columns(2)
        with rcol1:
            st.metric("Escalations", router_stats.get("escalations", 0))
        with rcol2:
            st.metric("Est. Cost", f"${router_stats.get('cost_usd', 0):.4f}")
        if router_stats.get("last_model") and router_stats["last_model"] != "—":
            st.caption(f"Last model: `{router_stats['last_model']}`")

    st.markdown("<br>", unsafe_allow_html=True)

    # Session context info
    st.subheader("💬 Current Task")
    if len(messages) > 0:
        st.caption(f"🔗 Conversation has context ({len(messages)} messages)")
        st.caption(f"🆔 Session: ...{st.session_state.session_id[-8:]}")
    else:
        st.caption("🆕 New task - no messages yet")

    st.markdown("<br>", unsafe_allow_html=True)

    # New task button
    if st.button("🆕 New Task", width="stretch"):
        history = agent_service.get_session_history(st.session_state.session_id)
        if history:
            save_before_new_task()
        else:
            # Empty session, just refresh
            st.session_state.session_id = str(uuid.uuid4())
            st.session_state.uploaded_docs = []
            st.session_state.uploaded_diagrams = []
            st.rerun()
    
    st.markdown("---")

    # Session Selection
    st.subheader("💾 Saved Sessions")
    
    # Search sessions
    search_query = st.text_input("🔍 Search sessions...", key="session_search", label_visibility="collapsed")
    
    active_authz = st.session_state.get("authz")
    owner_filter = active_authz.username if active_authz else None
    is_admin_filter = active_authz.is_admin if active_authz else False

    saved_sessions = run_async(agent_service.list_saved_sessions(owner=owner_filter, is_admin=is_admin_filter))
    
    if saved_sessions:
        # Filter sessions by search query
        if search_query:
            saved_sessions = [s for s in saved_sessions if search_query.lower() in s.get('title', '').lower()]
        
        session_options = {s['session_id']: f"{s.get('title', 'Untitled')} ({s.get('last_activity', '')[:10]})" for s in saved_sessions}
        
        # Add current session if not in list
        if st.session_state.session_id not in session_options:
            session_options[st.session_state.session_id] = "Current Session"
            
        selected_session_id = st.selectbox(
            "Load Session",
            options=list(session_options.keys()),
            format_func=lambda x: session_options[x],
            index=list(session_options.keys()).index(st.session_state.session_id) if st.session_state.session_id in session_options else 0
        )
        
        if selected_session_id != st.session_state.session_id:
            col1, col2 = st.columns(2)
            with col1:
                if st.button("🔄 Switch", width="stretch"):
                    if run_async(agent_service.load_saved_session(selected_session_id)):
                        st.session_state.session_id = selected_session_id
                        # Load uploaded files info from metadata
                        uploaded = agent_service.get_uploaded_files(selected_session_id)
                        st.session_state.uploaded_docs = [f['filename'] for f in uploaded['documents']]
                        st.session_state.uploaded_diagrams = [f['filename'] for f in uploaded['diagrams']]
                        st.rerun()
                    else:
                        st.error("Failed to load session")
            with col2:
                if st.button("🗑️ Delete", width="stretch"):
                    if run_async(agent_service.delete_saved_session(selected_session_id)):
                        st.success("Deleted")
                        st.rerun()
                    else:
                        st.error("Failed to delete")
    else:
        st.info("No saved sessions yet.")

    st.markdown("---")
    
    # Auto-save status
    st.caption("✅ Session Auto-save Enabled")
    
    st.caption("Powered by Advanced AI • v2.0")

# Main content area
st.title("WorkerXY - CoworkerX Workspace")

# Create main tabs dynamically based on RBAC role
active_authz = st.session_state.get("authz")
is_admin_user = bool(active_authz and (active_authz.is_admin or "admin" in active_authz.roles))

tab_titles = [
    "💬 Chat", "⏱️ Automata", "📦 Artifacts", "📡 Stream Logs",
    "⚠️ Errors", "🤖 A2A Agents", "🛠️ Skills", "🤖 Subagents", "🔌 MCP Servers", "📊 Monitorability"
]
if is_admin_user:
    tab_titles.append("🔍 Execution Traces")
    tab_titles.append("🔬 FGS Evaluator")

main_tabs = st.tabs(tab_titles)

tab_chat = main_tabs[0]
tab_automata = main_tabs[1]
tab_artifacts = main_tabs[2]
tab_logs = main_tabs[3]
tab_errors = main_tabs[4]
tab_a2a = main_tabs[5]
tab_skills = main_tabs[6]
tab_subagents = main_tabs[7]
tab_mcp = main_tabs[8]
tab_monitorability = main_tabs[9]
tab_traces = main_tabs[10] if is_admin_user else None
tab_fgs = main_tabs[11] if is_admin_user else None

with tab_chat:
    # Chat interface
    st.markdown("### Conversation")

    # Get chat history from agent service
    chat_history = agent_service.get_session_history(st.session_state.session_id)

    # Chat history container
    chat_container = st.container()

    with chat_container:
        if not chat_history:
            st.info("👋 Start a conversation by asking about network issues, diagnostics, or configurations!")
        else:
            for message in chat_history:
                if message['role'] == 'user':
                    st.markdown(f"""
                    <div class="chat-message user-message">
                        <small style="opacity: 0.8;">{message['timestamp']}</small>
                        <div style="margin-top: 0.5rem;"><strong>You:</strong> {message['content']}</div>
                    </div>
                    """, unsafe_allow_html=True)
                else:
                    st.markdown(f"""
                    <div class="chat-message assistant-message">
                        <small style="opacity: 0.6;">{message['timestamp']}</small>
                        <div style="margin-top: 0.5rem;"><strong>Assistant:</strong> {message['content']}</div>
                    </div>
                    """, unsafe_allow_html=True)
    
    # Chat input area
    st.markdown("---")
    
    # Streamlit Browser Web Audio Recorder
    hotkey_script = """
    <script>
    const doc = window.parent.document;
    doc.addEventListener('keydown', function(e) {
        if (e.altKey && e.key.toLowerCase() === 'm') {
            e.preventDefault();
            // Attempt to find Record, Stop, or Clear buttons by common aria-labels
            const stopBtn = doc.querySelector('[data-testid="stAudioInput"] button[aria-label*="Stop"], [data-testid="stAudioInput"] button[aria-label*="stop"]');
            const recordBtn = doc.querySelector('[data-testid="stAudioInput"] button[aria-label*="Record"], [data-testid="stAudioInput"] button[aria-label*="record"]');
            const clearBtn = doc.querySelector('[data-testid="stAudioInput"] button[aria-label*="Clear"], [data-testid="stAudioInput"] button[aria-label*="clear"]');
            
            if (stopBtn) {
                stopBtn.click();
            } else if (recordBtn) {
                recordBtn.click();
            } else if (clearBtn) {
                clearBtn.click();
                // Wait for React to reset the component, then click record
                setTimeout(() => {
                    const newRecordBtn = doc.querySelector('[data-testid="stAudioInput"] button[aria-label*="Record"], [data-testid="stAudioInput"] button[aria-label*="record"]');
                    if (newRecordBtn) newRecordBtn.click();
                }, 150);
            } else {
                // Fallback if labels differ: avoid standard download buttons
                const allBtns = doc.querySelectorAll('[data-testid="stAudioInput"] button');
                for (let b of allBtns) {
                    if (!b.getAttribute('aria-label') || !b.getAttribute('aria-label').toLowerCase().includes('download')) {
                        b.click();
                        break;
                    }
                }
            }
        }
    });
    </script>
    """
    components.html(hotkey_script, height=0, width=0)
    voice_audio = st.audio_input("Record Voice Query (Hotkey: Alt+M)", key="voice_input")
    
    col1, col2 = st.columns([5, 1])
    
    with col1:
        user_input = st.text_input(
            "Type your message...",
            key="user_input",
            placeholder="Ask me anything about your network...",
            label_visibility="collapsed"
        )
    
    with col2:
        send_button = st.button("Send 📤", width="stretch")
        
    # Auto-transcribe if new audio given
    if voice_audio is not None and voice_audio != st.session_state.get('last_audio'):
        st.session_state.last_audio = voice_audio
        with st.spinner("🎙️ Transcribing Voice..."):
            helper = VoiceHelper(mode=voice_mode, model=voice_model)
            logger.info(f"loaded voice helper: {type(helper)} from {__import__('inspect').getsourcefile(type(helper))}")
            logger.info(f"dir(helper): {dir(helper)}")
            text = run_async(helper.process_audio(voice_audio.getvalue()))
            if text and not text.startswith("Error"):
                user_input = text
                send_button = True
            else:
                st.error(text)
                
    # Handle message sending
    if send_button and user_input:
        logger.info(f"Send button clicked. User input: {user_input[:100]}...")
        logger.info(f"Session ID: {st.session_state.session_id}")
        logger.info(f"Selected model: {st.session_state.selected_model}")

        # Process message with agent streaming
        with st.status("🤖 Agent is thinking...", expanded=True) as status:
            try:
                logger.info("Creating response placeholder")
                response_placeholder = st.empty()
                response_data = {"content": ""}  # Use dict to allow modification in nested function

                # Stream response from agent
                async def stream_agent_response():
                    logger.info("Entered stream_agent_response async function")
                    chunk_count = 0
                    try:
                        logger.info("About to call agent_service.stream_response()")
                        async for chunk in agent_service.stream_response(
                            message=user_input,
                            session_id=st.session_state.session_id,
                            main_model=st.session_state.selected_model,
                            subagent_model=st.session_state.selected_subagent_model,
                            llm_proxy_base_url=st.session_state.proxy_base_url if st.session_state.get('proxy_enabled') else None,
                            llm_proxy_ssl_verify=False if (st.session_state.get('proxy_enabled') and st.session_state.get('proxy_no_verify')) else None,
                            custom_system_prompt=(st.session_state.custom_prompt_text if st.session_state.get("custom_prompt_mode") == "Custom" else None),
                            router_enabled=st.session_state.get('router_enabled', False),
                            routing_bias=st.session_state.get('routing_bias') if st.session_state.get('routing_bias') != "balanced" else None,
                            intelligent_analyzer=st.session_state.get('intelligent_analyzer', False),
                            analyzer_strategy=st.session_state.get('analyzer_strategy', 'existing_heuristic'),
                            decisions_options={"fallback_strategy": "existing_heuristic"} if st.session_state.get('analyzer_strategy') == 'openai_decisions' else None,
                            analyzer_model=st.session_state.get('analyzer_model') or None,
                            intelligent_evaluator=st.session_state.get('intelligent_evaluator', False),
                            evaluator_model=st.session_state.get('evaluator_model') or None,
                            history_feedback=st.session_state.get('history_feedback', False),
                            authz=st.session_state.get("authz"),
                        ):
                            chunk_count += 1
                            logger.info(f"UI received chunk #{chunk_count}, type: {chunk.get('type')}")

                            if chunk["type"] == "model" and chunk["content"]:
                                response_data["content"] += chunk["content"]
                                response_placeholder.markdown(response_data["content"] + "▌")
                                logger.debug(f"Updated UI with model content: {chunk['content'][:50]}...")

                            elif chunk["type"] == "tool":
                                tool_name = chunk.get("metadata", {}).get("tool_name", "unknown")
                                tool_content = chunk.get("content", "")
                                logger.info(f"Tool call displayed: {tool_name}")
                                with st.expander(f"🔧 Tool: {tool_name}", expanded=False):
                                    if tool_content:
                                        st.code(str(tool_content))
                                    else:
                                        st.write("Completed (no text output)")

                            elif chunk["type"] == "error":
                                logger.error(f"Error chunk received: {chunk['content']}")
                                st.error(f"Error: {chunk['content']}")

                        logger.info(f"Stream completed. Total chunks: {chunk_count}")
                    except Exception as e:
                        logger.error(f"Error in stream_agent_response: {e}", exc_info=True)
                        raise

                # Run streaming
                logger.info("Calling run_async(stream_agent_response())")
                run_async(stream_agent_response())
                logger.info("run_async completed")

                # Remove cursor
                response_placeholder.markdown(response_data["content"])

                status.update(label="✅ Response complete!", state="complete")
                logger.info("Status updated to complete")

                # Voice notification on successful response
                if voice_notify:
                    play_notification_sound("WorkerXY has finished")
                    # === PART 2 HOOKPOINT: TTS Response Readback ===
                    # When voice_mode TTS is enabled, replace or supplement the
                    # chime notification with a full readback of the response:
                    #   play_tts_response(response_data["content"])

            except Exception as e:
                logger.error(f"Error processing message: {str(e)}", exc_info=True)
                st.error(f"Error processing message: {str(e)}")
                import traceback
                st.code(traceback.format_exc())

                # Voice notification on error
                if voice_notify:
                    play_notification_sound("Error in response")

        logger.info("About to rerun Streamlit")
        st.rerun()

with tab_automata:
    # Automata — Scheduled Background Tasks
    st.markdown("### ⏱️ Automata — Scheduled Tasks")
    st.caption(
        "Schedule recurring tasks that run automatically in the background. "
        "Results are saved as Markdown log files after each execution."
    )

    # ---- Add Task Panel -------------------------------------------------------
    with st.expander("➕ Schedule a New Task", expanded=True):
        input_mode = st.radio(
            "Input Mode",
            ["🧠 Natural Language", "📋 Structured Form"],
            horizontal=True,
            key="automata_input_mode",
        )

        if input_mode == "🧠 Natural Language":
            st.caption(
                "Describe the task in plain English. "
                "The AI will extract the prompt, interval, and optional end time."
            )
            nlp_text = st.text_area(
                "Task description",
                placeholder='e.g. "Check ping to 8.8.8.8 every 5 minutes for 2 hours"',
                key="automata_nlp_text",
                height=80,
                label_visibility="collapsed",
            )
            if st.button(
                "🧠 Parse & Schedule with AI",
                key="automata_nlp_btn",
                width="stretch",
            ):
                if nlp_text.strip():
                    with st.spinner("🧠 AI is parsing your request..."):
                        parsed = agent_service.automata_parse_natural_language(nlp_text.strip())
                    if (
                        parsed
                        and "prompt" in parsed
                        and "interval_seconds" in parsed
                        and int(parsed.get("interval_seconds", 0)) > 0
                    ):
                        with st.spinner("⏳ Scheduling task..."):
                            task_id = agent_service.automata_add_task(
                                prompt=parsed["prompt"],
                                interval_seconds=int(parsed["interval_seconds"]),
                                end_time=parsed.get("end_time"),
                                run_immediately=parsed.get("run_immediately", True),
                            )
                        if task_id and not task_id.startswith("Error"):
                            st.success(
                                f"✅ Task scheduled!\n"
                                f"**ID:** `{task_id}`  •  "
                                f"**Prompt:** {parsed['prompt']}  •  "
                                f"**Interval:** {parsed['interval_seconds']}s"
                            )
                            st.rerun()
                        else:
                            st.error(f"Failed to schedule: {task_id}")
                    else:
                        st.error(
                            "❌ Could not parse interval from your description. "
                            'Try: \'check ping every 5 minutes\' or \'every 1 hour monitor CPU\''
                        )
                        if parsed:
                            st.warning(
                                f"ℹ️ LLM returned: `{parsed}` — "
                                "check that `interval_seconds` is present and > 0."
                            )
                else:
                    st.warning("Please enter a task description first.")

        else:  # Structured Form
            auto_prompt = st.text_area(
                "Task Prompt *",
                placeholder="e.g. Ping 8.8.8.8 and report average latency",
                key="automata_struct_prompt",
                height=80,
            )
            col_sa, col_sb = st.columns(2)
            with col_sa:
                auto_interval_val = st.number_input(
                    "Interval",
                    min_value=1,
                    value=5,
                    key="automata_struct_ival",
                )
            with col_sb:
                auto_interval_unit = st.selectbox(
                    "Unit",
                    ["seconds", "minutes", "hours"],
                    index=1,
                    key="automata_struct_unit",
                )
            _unit_map = {"seconds": 1, "minutes": 60, "hours": 3600}
            auto_interval_s = int(auto_interval_val * _unit_map[auto_interval_unit])

            col_sc, col_sd = st.columns(2)
            with col_sc:
                auto_use_end = st.toggle(
                    "Set End Time", value=False, key="automata_struct_use_end"
                )
            with col_sd:
                auto_run_imm = st.toggle(
                    "Run Immediately", value=True, key="automata_struct_run_imm"
                )

            auto_end_iso = None
            if auto_use_end:
                col_se, col_sf = st.columns(2)
                with col_se:
                    auto_end_date = st.date_input("End Date", key="automata_struct_end_date")
                with col_sf:
                    auto_end_time = st.time_input("End Time", key="automata_struct_end_time")
                from datetime import datetime as _dt, date as _date
                auto_end_iso = _dt.combine(auto_end_date, auto_end_time).isoformat()

            if st.button(
                "➕ Schedule Task",
                key="automata_struct_btn",
                width="stretch",
            ):
                if auto_prompt.strip() and auto_interval_s > 0:
                    with st.spinner("⏳ Scheduling..."):
                        task_id = agent_service.automata_add_task(
                            prompt=auto_prompt.strip(),
                            interval_seconds=auto_interval_s,
                            end_time=auto_end_iso,
                            run_immediately=auto_run_imm,
                        )
                    if task_id and not task_id.startswith("Error"):
                        st.success(f"✅ Task scheduled! **ID:** `{task_id}`")
                        st.rerun()
                    else:
                        st.error(f"Failed to schedule: {task_id}")
                else:
                    st.error("Please enter a task prompt and a positive interval.")

    st.markdown("---")

    # ---- Task List ------------------------------------------------------------
    _tasks = agent_service.automata_list_tasks()
    _active_count = sum(1 for _t in _tasks if _t.get("enabled", False))

    hdr_col1, hdr_col2 = st.columns([5, 1])
    with hdr_col1:
        st.markdown(f"#### Tasks ({_active_count} active / {len(_tasks)} total)")
    with hdr_col2:
        if st.button("🔄 Refresh", key="automata_refresh_btn"):
            st.rerun()

    if not _tasks:
        st.info("📋 No tasks scheduled yet. Add one above!")
    else:
        for _task in _tasks:
            _tid = _task.get("id", "?")
            _tprompt = _task.get("prompt", "")
            _tenabled = _task.get("enabled", False)
            _tstale = _task.get("stale", False)
            _tlast_status = _task.get("last_status", "Unknown")
            _tlast_run = _task.get("last_run", "Never")
            _tinterval_s = _task.get("interval_seconds", 0)
            _tend_raw = _task.get("end_time")

            # Format interval string
            if _tinterval_s >= 3600:
                _tinterval_str = f"{_tinterval_s / 3600:.1f}h"
            elif _tinterval_s >= 60:
                _tinterval_str = f"{_tinterval_s / 60:.1f}m"
            else:
                _tinterval_str = f"{_tinterval_s}s"

            # Status badge
            if not _tenabled:
                if _tstale and _tlast_status == "Expired":
                    _tbadge = "⏳ Expired"
                elif _tstale:
                    _tbadge = "🟡 Stale"
                else:
                    _tbadge = "🔴 Stopped"
            elif isinstance(_tlast_status, str) and _tlast_status.startswith("error"):
                _tbadge = "❌ Error"
            else:
                _tbadge = "🟢 Active"

            _tprompt_short = _tprompt[:80] + "…" if len(_tprompt) > 80 else _tprompt

            with st.expander(
                f"{_tbadge}  `{_tid}`  —  {_tprompt_short}  ·  every {_tinterval_str}"
            ):
                det_c1, det_c2, det_c3 = st.columns(3)
                with det_c1:
                    st.markdown(f"**Last Run:** {_tlast_run}")
                with det_c2:
                    st.markdown(f"**Ends:** {_tend_raw or 'Forever'}")
                with det_c3:
                    st.markdown(f"**Status:** {_tlast_status}")

                st.markdown(f"**Full Prompt:** {_tprompt}")
                st.markdown("")

                # Action buttons
                btn_c1, btn_c2, btn_c3, btn_c4 = st.columns(4)
                with btn_c1:
                    if _tenabled:
                        if st.button("⏹ Stop", key=f"auto_stop_{_tid}", width="stretch"):
                            agent_service.automata_stop_task(_tid)
                            st.rerun()
                    else:
                        if st.button("▶️ Resume", key=f"auto_resume_{_tid}", width="stretch"):
                            agent_service.automata_resume_task(_tid)
                            st.rerun()
                with btn_c2:
                    if st.button("🗑️ Remove", key=f"auto_remove_{_tid}", width="stretch"):
                        agent_service.automata_remove_task(_tid)
                        st.rerun()
                with btn_c3:
                    _new_ival = st.number_input(
                        "New interval (s)",
                        min_value=1,
                        value=max(1, _tinterval_s),
                        key=f"auto_upd_ival_{_tid}",
                        label_visibility="collapsed",
                    )
                with btn_c4:
                    if st.button("⟳ Update", key=f"auto_upd_btn_{_tid}", width="stretch"):
                        agent_service.automata_update_interval(_tid, int(_new_ival))
                        st.rerun()

                # Log viewer
                _tlogs = agent_service.automata_get_logs(_tid)
                if _tlogs:
                    st.markdown(f"**📋 Execution Logs ({len(_tlogs)} files):**")
                    _tlog_names = [p.name for p in _tlogs]
                    _tselected = st.selectbox(
                        "Select log",
                        _tlog_names,
                        key=f"auto_log_sel_{_tid}",
                        label_visibility="collapsed",
                    )
                    if _tselected:
                        _tlog_content = agent_service.automata_read_log(_tselected)
                        st.markdown(_tlog_content)
                else:
                    st.caption("🗒️ No execution logs yet — logs appear after the first run.")

with tab_artifacts:
    # Artifacts view
    st.markdown("### Generated Artifacts")

    artifacts = agent_service.get_session_artifacts(st.session_state.session_id)

    if not artifacts:
        st.info("📦 No artifacts generated yet. Start chatting to create artifacts!")
    else:
        for idx, artifact in enumerate(artifacts):
            artifact_name = artifact.get('name', f'Artifact_{idx+1}')
            artifact_type = artifact.get('type', 'Unknown')
            artifact_timestamp = artifact.get('timestamp', 'N/A')
            artifact_content = artifact.get('content', '')
            artifact_lang = artifact.get('language', 'text')

            with st.expander(f"📄 {artifact_name} ({artifact_type}) - {artifact_timestamp}"):
                if artifact_type.startswith('code/'):
                    st.code(artifact_content, language=artifact_lang)
                else:
                    st.write(artifact_content)

                col1, col2 = st.columns(2)
                with col1:
                    if st.button(f"📥 Download", key=f"download_{idx}"):
                        st.download_button(
                            label="Download",
                            data=artifact_content,
                            file_name=f"{artifact_name}.txt",
                            mime="text/plain",
                            key=f"download_btn_{idx}"
                        )

with tab_logs:
    # Stream logs
    st.markdown("### Processing Stream Logs")

    stream_logs = agent_service.get_stream_logs(st.session_state.session_id)

    if not stream_logs:
        st.info("📡 No stream logs yet.")
    else:
        # Show most recent first
        for log in reversed(stream_logs):
            log_timestamp = log.get('timestamp', 'N/A')
            log_event = log.get('event', 'Unknown')
            log_details = log.get('details', '')

            st.markdown(f"""
            <div style="background-color: #f0f8ff; padding: 1rem; border-radius: 8px; margin-bottom: 0.5rem; border-left: 4px solid #667eea;">
                <strong>{log_timestamp}</strong> - {log_event}<br>
                <small style="opacity: 0.8;">{log_details}</small>
            </div>
            """, unsafe_allow_html=True)

with tab_errors:
    # Errors view
    st.markdown("### Error Logs")

    errors = agent_service.get_errors(st.session_state.session_id)

    if not errors:
        st.success("✅ No errors reported!")
    else:
        for error in errors:
            error_timestamp = error.get('timestamp', 'N/A')
            error_message = error.get('message', 'Unknown error')
            error_traceback = error.get('traceback', '')

            st.error(f"**{error_timestamp}** - {error_message}")
            if error_traceback:
                with st.expander("Details"):
                    st.code(error_traceback)

with tab_a2a:
    # A2A Agents view
    st.markdown("### Agent-to-Agent Network")
    
    col1, col2 = st.columns([4, 1])
    with col1:
        st.caption("Discover and communicate with specialized remote agents")
    with col2:
        if st.button("🔄 Refresh", key="refresh_a2a", width="stretch"):
            with st.spinner("Refreshing agents..."):
                run_async(agent_service.refresh_a2a_agents())
            st.rerun()
    
    # Auto-refresh mechanism using session state
    if 'a2a_last_refresh' not in st.session_state:
        st.session_state.a2a_last_refresh = 0
    
    import time
    current_time = time.time()
    
    # Auto-refresh every 30 seconds, but only if we're viewing this tab
    # This prevents refresh on initial load
    should_refresh = (current_time - st.session_state.a2a_last_refresh > 30) and st.session_state.a2a_last_refresh > 0
    
    if should_refresh:
        with st.spinner("Auto-refreshing agents..."):
            try:
                run_async(agent_service.refresh_a2a_agents())
                st.session_state.a2a_last_refresh = current_time
            except Exception as e:
                st.error(f"Failed to refresh agents: {e}")
                logger.error(f"Auto-refresh failed: {e}", exc_info=True)
    elif st.session_state.a2a_last_refresh == 0:
        # First time viewing this tab, set the timestamp
        st.session_state.a2a_last_refresh = current_time
    
    a2a_agents = run_async(agent_service.get_a2a_agents())
    
    if not a2a_agents:
        st.info("🤖 No A2A agents configured. Add agents to `a2a_capability/agents_registry.json` to get started.")
        st.markdown("""
        **Example registry format:**
        ```json
        {
            "dns_deepagent": "http://localhost:8003",
            "dhcp_deepagent": "http://localhost:8004"
        }
        ```
        """)
    else:
        # Display agents in expandable cards
        for agent_name, agent_info in a2a_agents.items():
            status_icon = "🟢" if agent_info['online'] else "🔴"
            status_text = "Online" if agent_info['online'] else "Offline"
            status_color = "green" if agent_info['online'] else "red"
            
            with st.expander(f"{status_icon} **{agent_name}** - {status_text}", expanded=agent_info['online']):
                col_a, col_b = st.columns([3, 1])
                
                with col_a:
                    st.markdown(f"**URL:** `{agent_info['url']}`")
                    
                    if agent_info['online']:
                        st.markdown(f"**Description:** {agent_info.get('description', 'N/A')}")
                        st.markdown(f"**Version:** {agent_info.get('version', 'N/A')}")
                        
                        capabilities = agent_info.get('capabilities', [])
                        if capabilities:
                            st.markdown("**Capabilities:**")
                            for cap in capabilities:
                                st.markdown(f"  • {cap}")
                    else:
                        st.warning("⚠️ Agent is offline or unreachable. Check if the agent server is running.")
                
                with col_b:
                    if agent_info['online']:
                        st.success("✅ Available")
                    else:
                        st.error("❌ Unavailable")

with tab_skills:
    # Skills view
    st.markdown("### Agent Skills")
    active_authz = st.session_state.get("authz")
    from rbac.ownership import can_create_skill, can_edit_skill, get_skill_owner
    
    col1, col2 = st.columns([4, 1])
    with col1:
        st.caption("Manage skills conforming to the AgentSkills.io specification")
    with col2:
        if can_create_skill(active_authz):
            if st.button("➕ Add New Skill", width="stretch"):
                add_skill_dialog()
        else:
            st.button("➕ Add New Skill", width="stretch", disabled=True, help="Disabled for your role")
            
    st.markdown("---")
    
    if SKILLS_DIR.exists() and SKILLS_DIR.is_dir():
        user_skill_dirs = [d for d in SKILLS_DIR.iterdir() if d.is_dir()]
    else:
        user_skill_dirs = []
        
    if DEFAULT_SKILLS_DIR.exists() and DEFAULT_SKILLS_DIR.is_dir():
        default_skill_dirs = [d for d in DEFAULT_SKILLS_DIR.iterdir() if d.is_dir()]
    else:
        default_skill_dirs = []

    # Combine unique skills from both directories (user overrides default if same name)
    skill_dirs_dict = {d.name: d for d in default_skill_dirs}
    for d in user_skill_dirs:
        skill_dirs_dict[d.name] = d

    skill_dirs = list(skill_dirs_dict.values())

    if not skill_dirs:
        st.info("No skills found. Click 'Add New Skill' to create one.")
    else:
        for skill_dir in skill_dirs:
            skill_file = skill_dir / 'SKILL.md'
            if skill_file.exists():
                is_enabled = get_skill_state(skill_dir.name)
                is_system_skill = (DEFAULT_SKILLS_DIR.exists() and (DEFAULT_SKILLS_DIR / skill_dir.name / 'SKILL.md').exists())

                skill_meta = {}
                try:
                    raw_text = skill_file.read_text()
                    if raw_text.startswith("---\n"):
                        parts = raw_text.split("---\n", 2)
                        if len(parts) >= 3:
                            parsed_fm = yaml.safe_load(parts[1]) or {}
                            skill_meta = parsed_fm.get("metadata", {})
                except Exception:
                    pass

                owner_name = "System" if is_system_skill else get_skill_owner(skill_meta)
                badge_label = f" [{owner_name}]"

                # Use columns to align the expander and the toggle
                header_col1, header_col2 = st.columns([4, 1])
                with header_col1:
                    expander_label = f"🛠️ {skill_dir.name}{badge_label}" + ("" if is_enabled else " (Disabled)")
                    expander = st.expander(expander_label)
                with header_col2:
                    new_state = st.toggle("Enable", value=is_enabled, key=f"toggle_skill_{skill_dir.name}")
                    if new_state != is_enabled:
                        set_skill_state(skill_dir.name, new_state)
                        # Reload the agent for this session to apply the new skills
                        if st.session_state.get('agent_service'):
                            run_async(agent_service.get_agent_for_session(
                                session_id=st.session_state.session_id,
                                authz=active_authz,
                                main_model=st.session_state.selected_model,
                                subagent_model=st.session_state.selected_subagent_model,
                                force_reload=True,
                            ))
                        st.rerun()

                with expander:
                    try:
                        content = skill_file.read_text()
                        st.markdown(content)
                        if can_edit_skill(skill_dir, skill_meta, active_authz, system_skills_dir=DEFAULT_SKILLS_DIR):
                            if st.button("✏️ Edit Skill", key=f"edit_skill_{skill_dir.name}"):
                                add_skill_dialog(existing_name=skill_dir.name, existing_content=content, existing_skill_dir=skill_dir)
                    except Exception as e:
                        st.error(f"Error reading skill file: {e}")
            else:
                with st.expander(f"🛠️ {skill_dir.name} (Incomplete)"):
                    st.warning(f"Missing SKILL.md in {skill_dir}")

with tab_subagents:
    st.markdown("### Subagents")
    active_authz = st.session_state.get("authz")
    from rbac.ownership import can_create_resources, can_create_subagent, can_edit_subagent, get_subagent_owner

    col1, col2, col3 = st.columns([3, 1, 1])
    with col1:
        st.caption("Manage built-in and third-party subagents")
    with col2:
        if can_create_subagent(active_authz):
            if st.button("➕ Add New Subagent", width="stretch"):
                add_subagent_dialog()
        else:
            st.button("➕ Add New Subagent", width="stretch", disabled=True, help="Requires 'cap_subagent_creator' capability")
    with col3:
        if st.button("🔄 Reload Main Agent", width="stretch"):
            with st.spinner("Reloading main agent..."):
                try:
                    run_async(agent_service.get_agent_for_session(
                        session_id=st.session_state.session_id,
                        authz=active_authz,
                        main_model=st.session_state.selected_model,
                        subagent_model=st.session_state.selected_subagent_model,
                        llm_proxy_base_url=st.session_state.get('proxy_base_url') or None,
                        llm_proxy_ssl_verify=False if st.session_state.get('proxy_no_verify') else None,
                        force_reload=True,
                    ))
                    st.success("Main agent reloaded successfully!")
                except Exception as e:
                    st.error(f"Failed to reload agent: {str(e)}")
            
    st.markdown("---")
    
    # ── 1. Built-in System Subagents ──────────────────────────────────────────
    st.subheader("⚙️ Built-in System Subagents")
    st.caption("Core subagents shipped with workerXY. Use toggles to enable/disable (requires Main Agent Reload).")
    
    from utils.subagent_control import get_subagent_state, set_subagent_state
    import subagents as builtin_subagents_mod
    
    builtin_list = []
    for attr_name in getattr(builtin_subagents_mod, "__all__", []):
        sa_dict = getattr(builtin_subagents_mod, attr_name, None)
        if isinstance(sa_dict, dict) and "name" in sa_dict:
            builtin_list.append(sa_dict)
            
    if active_authz and not active_authz.is_admin:
        builtin_list = [sa for sa in builtin_list if sa["name"] in active_authz.allowed_subagents]

    if not builtin_list:
        st.info("No built-in subagents available for your role.")
    else:
        for sa in builtin_list:
            sa_name = sa["name"]
            is_enabled = get_subagent_state(sa_name)
            enabled_icon = "🟢" if is_enabled else "🔴"
            
            with st.expander(f"{enabled_icon} {sa_name} [Built-in]"):
                st.markdown(f"**Description:** {sa.get('description', 'N/A')}")
                prompt_preview = sa.get('system_prompt', '')
                if len(prompt_preview) > 250:
                    prompt_preview = prompt_preview[:250] + "..."
                st.markdown(f"**System Prompt:**\n```text\n{prompt_preview}\n```")
                
                new_state = st.toggle(
                    "Enable Subagent",
                    value=is_enabled,
                    key=f"builtin_toggle_{sa_name}"
                )
                if new_state != is_enabled:
                    set_subagent_state(sa_name, new_state)
                    st.success(f"Updated '{sa_name}' state to {'Enabled' if new_state else 'Disabled'}. Click 'Reload Main Agent' to apply.")
                    st.rerun()

    st.markdown("---")

    # ── 2. Third-Party Plugin Subagents ───────────────────────────────────────
    st.subheader("🧩 Custom Third-Party Subagents")
    st.caption("User-defined subagents stored in `~/.net-deepagent/net-agent/subagents/`")

    if SUBAGENTS_DIR.exists() and SUBAGENTS_DIR.is_dir():
        subagent_dirs = [d for d in SUBAGENTS_DIR.iterdir() if d.is_dir()]
        
        if not subagent_dirs:
            st.info("No custom subagents found. Click 'Add New Subagent' above to create one.")
        else:
            for subagent_dir in subagent_dirs:
                agent_file = subagent_dir / 'agent.json'
                if agent_file.exists():
                    try:
                        with open(agent_file, 'r') as f:
                            agent_data = json.load(f)
                        
                        enabled_status = "🟢" if agent_data.get("enabled") else "🔴"
                        owner_name = get_subagent_owner(agent_data)
                        with st.expander(f"{enabled_status} {agent_data.get('name', subagent_dir.name)} [Owner: {owner_name}]"):
                            st.json(agent_data)
                            if can_edit_subagent(agent_data, is_builtin=False, authz=active_authz):
                                if st.button("✏️ Edit Subagent", key=f"edit_subagent_{subagent_dir.name}"):
                                    add_subagent_dialog(existing_data=agent_data, is_builtin=False)
                    except Exception as e:
                        with st.expander(f"⚠️ {subagent_dir.name} (Error)"):
                            st.error(f"Error reading agent.json: {e}")
                else:
                    with st.expander(f"🤖 {subagent_dir.name} (Incomplete)"):
                        st.warning(f"Missing agent.json in {subagent_dir}")
    else:
        st.info("Subagents directory not found. It will be created when you add a subagent.")

# Display uploaded files summary
uploaded_files = agent_service.get_uploaded_files(st.session_state.session_id)
if uploaded_files['documents'] or uploaded_files['diagrams']:
    st.markdown("---")
    st.subheader("📁 Uploaded Files")

    col1, col2 = st.columns(2)

    with col1:
        if uploaded_files['documents']:
            st.markdown("**📄 Documents:**")
            for doc in uploaded_files['documents']:
                st.caption(f"• {doc.get('filename', 'Unknown')}")

    with col2:
        if uploaded_files['diagrams']:
            st.markdown("**🖼️ Diagrams:**")
            for diagram in uploaded_files['diagrams']:
                st.caption(f"• {diagram.get('filename', 'Unknown')}")

with tab_mcp:
    st.markdown("### 🔌 MCP Servers")
    st.caption("Manage available MCP tool servers. Changes are saved to your user overrides.")
    
    from utils.mcp_tool_loader import merge_server_configs, _DEFAULT_CONFIG, _USER_CONFIG
    import json
    
    servers = merge_server_configs(_DEFAULT_CONFIG, _USER_CONFIG, include_disabled=True)
    active_authz = st.session_state.get("authz")
    if active_authz and not active_authz.is_admin:
        servers = [
            s for s in servers 
            if s["name"] in active_authz.allowed_mcp_servers or f"cap_mcp_{s['name']}" in active_authz.capability_ids
        ]
    
    if not servers:
        st.info("No MCP servers assigned to your role.")
    for server in servers:
        name = server["name"]
        with st.expander(f"{'✅' if server.get('enabled', True) else '❌'} {name}"):
            with st.form(key=f"mcp_form_{name}"):
                new_url = st.text_input("URL", value=server.get("url", ""))
                new_enabled = st.checkbox("Enabled", value=server.get("enabled", True))
                new_prefix = st.checkbox("Prefix Tools (server_name__tool)", value=server.get("prefix", True))
                new_critical = st.checkbox("Critical (Fail fast if unreachable)", value=server.get("critical", False))
                
                if st.form_submit_button("Save Changes"):
                    import copy
                    from pathlib import Path
                    
                    # Ensure dir
                    user_conf = Path(_USER_CONFIG)
                    user_conf.parent.mkdir(parents=True, exist_ok=True)
                    
                    # Load existing user config
                    existing_user = {"servers": []}
                    if user_conf.exists():
                        try:
                            with open(user_conf, 'r') as f:
                                existing_user = json.load(f)
                        except:
                            pass
                    
                    # Find and update or append
                    updated = False
                    for u_srv in existing_user.get("servers", []):
                        if u_srv.get("name") == name:
                            u_srv["url"] = new_url
                            u_srv["enabled"] = new_enabled
                            u_srv["prefix"] = new_prefix
                            u_srv["critical"] = new_critical
                            updated = True
                            break
                    
                    if not updated:
                        new_entry = copy.deepcopy(server)
                        new_entry["url"] = new_url
                        new_entry["enabled"] = new_enabled
                        new_entry["prefix"] = new_prefix
                        new_entry["critical"] = new_critical
                        existing_user.setdefault("servers", []).append(new_entry)
                        
                    # Write back
                    with open(user_conf, 'w') as f:
                        json.dump(existing_user, f, indent=2)
                        
                    st.success(f"Updated {name}! Reloading main agent...")
                    # Trigger reload
                    try:
                        run_async(agent_service.initialize(
                            main_model=st.session_state.selected_model,
                            subagent_model=st.session_state.selected_subagent_model,
                            llm_proxy_base_url=st.session_state.get('proxy_base_url') or None,
                            llm_proxy_ssl_verify=False if st.session_state.get('proxy_no_verify') else None
                        ))
                    except Exception as e:
                        st.error(f"Failed to reload agent: {str(e)}")
                    st.rerun()


with tab_monitorability:
    from monitorability.monitorability_config import monitorability_enabled
    st.markdown("### 📊 Monitorability")
    active_authz = st.session_state.get("authz")
    if active_authz and not active_authz.is_admin:
        st.error("🔒 Admin access required to view Monitorability reviews and evaluation metrics.")
    elif not monitorability_enabled():
        st.warning("⏸️ Monitorability recording is currently paused. Enable it from the sidebar to record new task outcomes.")
    
    @st.cache_resource
    def init_monitorability_dbs():
        from monitorability.accuracy_recorder import get_recorder, get_db
        from monitorability.efficiency_recorder import get_efficiency_recorder, get_efficiency_db
        from monitorability.it_task_db import get_it_task_recorder, get_it_task_db
        
        # Actively force the creation of the _db_singleton objects
        run_async(get_recorder())
        run_async(get_efficiency_recorder())
        run_async(get_it_task_recorder())
        
        return get_db(), get_efficiency_db(), get_it_task_db()

    db, eff_db, it_db = init_monitorability_dbs()
    if not db:
        st.info("No recorded data found yet. Please complete a task with Monitorability enabled.")
    else:
        sub1, sub2, sub3, sub4, sub5, sub6 = st.tabs([
            "🔍 Review Queue", "📈 Accuracy Dashboard",
            "🔧 Confidence Calibration", "⏱️ Efficiency Dashboard",
            "🎯 Agency Task Quality", "✅ Reviewed Items"
        ])
        with sub1:
            st.markdown("#### Review Queue")
            pending = run_async(db.get_pending_reviews())
            if not pending:
                st.success("No pending tasks to review.")
            else:
                for task in pending:
                    with st.expander(f"Task: {task['task_id']} | Severity: {task['severity'].upper()} | Confidence: {task.get('confidence')} | Agent: {task.get('agent_id')}"):
                        st.write(f"**Task Prompt:** {task.get('task_input') or 'N/A'}")
                        st.write(f"**Model:** {task.get('llm_model') or 'N/A'}")
                        
                        tools_raw = task.get('tool_outputs')
                        st.write("**Tools:**")
                        if isinstance(tools_raw, list) and tools_raw and isinstance(tools_raw[0], dict):
                            for t in tools_raw:
                                st.write(f"- `{t.get('name')}`: {t.get('args')}")
                            else:
                                st.write(str(tools_raw))
                            st.text_area("Agent Output", task['agent_output'], height=150, disabled=True, key=f"out_{task['task_id']}")
                            
                            with st.form(key=f"form_{task['task_id']}"):
                                st.radio("Accuracy", ["CORRECT", "PARTIALLY_CORRECT", "INCORRECT", "UNKNOWN"], key=f"label_{task['task_id']}")
                                st.radio("Efficiency", ["OPTIMAL", "SUBOPTIMAL", "INEFFICIENT", "UNKNOWN"], key=f"eff_{task['task_id']}")
                                st.text_area("Review Comments", key=f"comment_{task['task_id']}")
                                if st.form_submit_button("Submit Review"):
                                    run_async(db.add_review(
                                        task_id=task['task_id'],
                                        review_result=st.session_state[f"label_{task['task_id']}"],
                                        efficiency_result=st.session_state[f"eff_{task['task_id']}"],
                                        comments=st.session_state[f"comment_{task['task_id']}"]
                                    ))
                                    st.success("Review submitted!")
                                    st.rerun()
            with sub2:
                st.markdown("#### Accuracy Dashboard")
                stats = run_async(db.compute_accuracy_stats())
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Overall Accuracy", f"{stats['overall_accuracy']*100:.1f}%")
                c2.metric("Weighted Accuracy", f"{stats['weighted_accuracy']*100:.1f}%")
                c3.metric("Total Reviewed", stats['total_reviewed'])
                c4.metric("Pending Reviews", stats['total_pending'])
                
                if stats['per_agent']:
                    st.markdown("##### Per Agent Accuracy")
                    st.bar_chart(stats['per_agent'])
                
                if stats['weekly_trend']:
                    st.markdown("##### Weekly Trend")
                    trend_data = {t['week']: t['weighted_accuracy'] for t in stats['weekly_trend']}
                    st.line_chart(trend_data)
                    
            with sub3:
                st.markdown("#### Confidence Calibration")
                all_reviews = run_async(db.get_all_reviews())
                if all_reviews:
                    import pandas as pd
                    df = pd.DataFrame(all_reviews)
                    if 'confidence' in df.columns:
                        st.dataframe(df[['task_id', 'confidence', 'review_result', 'severity']])
                        
                        plot_df = df.dropna(subset=['confidence']).copy()
                        if not plot_df.empty:
                            st.markdown("##### Confidence vs. Accuracy Plot")
                            st.scatter_chart(
                                data=plot_df,
                                x='confidence',
                                y='review_result',
                                color='severity'
                            )
                else:
                    st.info("No reviews yet.")
                    
            with sub4:
                st.markdown("#### Efficiency Dashboard")
                from monitorability.efficiency_recorder import get_efficiency_db
                eff_db = get_efficiency_db()
                if eff_db:
                    metrics = run_async(eff_db.get_metrics())
                    if metrics["total_events"] == 0:
                        st.info("No efficiency metrics recorded yet.")
                    else:
                        c1, c2, c3, c4 = st.columns(4)
                        c1.metric("Avg Tool Calls / Task", f"{metrics['avg_tool_calls_per_task']}")
                        c2.metric("Avg Duration (s)", f"{metrics['avg_task_duration']}")
                        c3.metric("Tool Calls to Success Ratio", f"{metrics['tool_calls_to_success_ratio']}")
                        c4.metric("Total Events", metrics["total_events"])
                        
                        st.markdown("##### Task Status Breakdown")
                        breakdown = {k: v for k, v in metrics["status_breakdown"].items() if v > 0}
                        st.bar_chart(breakdown)
                        
                        st.markdown("##### Human Efficiency Ratings")
                        eff_stats = stats.get("efficiency_breakdown", {})
                        eff_breakdown = {k: v for k, v in eff_stats.items() if v > 0 and k != "UNKNOWN"}
                        if eff_breakdown:
                            st.bar_chart(eff_breakdown)
                        else:
                            st.info("No human efficiency ratings recorded yet.")
                            
                        st.markdown("##### Task Duration Trend")
                        if metrics["trend"]:
                            import pandas as pd
                            trend_df = pd.DataFrame(metrics["trend"])
                            trend_df["timestamp"] = pd.to_datetime(trend_df["timestamp"])
                            trend_df = trend_df.set_index("timestamp")
                            st.line_chart(trend_df["duration_seconds"])
                            
                        st.markdown("##### Task Log (Last 10 Tasks)")
                        if metrics["trend"]:
                            for t in reversed(metrics["trend"][-10:]):
                                with st.expander(f"Task: {t.get('task_id')} | Duration: {t.get('duration_seconds')}s | Tools: {t.get('tool_call_count')} | Status: {t.get('task_status').upper()}"):
                                    st.write(f"**Task Prompt:** {t.get('task_input') or 'N/A'}")
                                    st.write(f"**Model:** {t.get('llm_model') or 'N/A'}")
                                    st.write("**Tools:**")
                                    tool_details = t.get('tool_details', [])
                                    if tool_details:
                                        for td in tool_details:
                                            st.write(f"- `{td.get('name')}`: {td.get('args')}")
                                    else:
                                        st.write("No tools called or args missing.")
                else:
                    st.warning("Efficiency DB not initialized.")

        with sub6:
            st.markdown("#### ✅ Reviewed Items")
            all_reviews = run_async(db.get_all_reviews())
            if not all_reviews:
                st.info("No reviewed items yet.")
            else:
                import pandas as pd
                import json
                df = pd.DataFrame(all_reviews)
                # Keep only relevant columns and rename for display
                display_df = df[['task_timestamp', 'task_id', 'review_result', 'efficiency_result', 'agent_id', 'comments']]
                display_df = display_df.rename(columns={
                    'task_timestamp': 'Timestamp',
                    'task_id': 'Task ID',
                    'review_result': 'Accuracy Verdict',
                    'efficiency_result': 'Efficiency Verdict',
                    'agent_id': 'Agent',
                    'comments': 'Comments'
                })
                event = st.dataframe(
                    display_df, 
                    use_container_width=True,
                    on_select="rerun",
                    selection_mode="single-row"
                )
                
                selected_rows = event.selection.rows
                if selected_rows:
                    selected_idx = selected_rows[0]
                    selected_task_id = display_df.iloc[selected_idx]['Task ID']
                    selected_review = next((r for r in all_reviews if r['task_id'] == selected_task_id), None)
                    
                    if selected_review:
                        st.markdown("---")
                        st.markdown(f"##### Details for Task: `{selected_task_id}`")
                        
                        tools_raw = selected_review.get('tool_outputs')
                        st.write("**Tools Executed:**")
                        if isinstance(tools_raw, str):
                            try:
                                tools_raw = json.loads(tools_raw)
                            except:
                                pass
                                
                        if isinstance(tools_raw, list) and tools_raw and isinstance(tools_raw[0], dict):
                            for t in tools_raw:
                                latency = t.get('latency_seconds')
                                latency_str = f" (Latency: {latency:.2f}s)" if latency is not None else ""
                                st.write(f"- `{t.get('name')}`{latency_str}: {t.get('args')}")
                        else:
                            st.write("No tools were called or tool data is missing.")

        with sub5:
            st.markdown("#### 🎯 Agency Task Quality")

            from monitorability.it_task_db import (
                ITTaskEvaluationRecorder,
                TASK_CATEGORIES, ENVIRONMENTS, PRIORITIES,
                ROOT_CAUSE_CATEGORIES,
                DIM_OBJECTIVE_GRADES, DIM_ROOT_CAUSE_GRADES, DIM_SOLUTION_GRADES,
                DIM_EFFICIENCY_GRADES, DIM_SIDE_EFFECTS_GRADES, DIM_DURABILITY_GRADES,
                DIM_SAFETY_GRADES, DIM_DIAGNOSIS_GRADES,
                SCORING_WEIGHTS,
            )

            def _build_llm_eval_prompt(task: dict) -> str:
                """Build a structured prompt asking the LLM to score an IT task evaluation."""
                return f"""You are an expert IT and network engineering evaluator.

A network/IT agent completed the following task. Evaluate it across the 8 dimensions below.
Return ONLY a valid JSON object with the exact keys shown. No prose, no markdown, just JSON.

## Task Details
- Category: {task.get('task_category', 'unknown')}
- Objective: {task.get('objective', 'N/A')}
- Environment: {task.get('environment', 'N/A')}
- Priority: {task.get('priority', 'N/A')}

## Required JSON output format
{{
  "dim_objective_achievement": "<full|partial|none>",
  "dim_root_cause_id": "<root_cause_identified|proximate_cause_only|misidentified|unidentified>",
  "dim_solution_quality": "<optimal|acceptable|workaround|band_aid|harmful>",
  "dim_diagnostic_efficiency": "<excellent|adequate|poor>",
  "dim_side_effects": "<none_detected|minor|significant>",
  "dim_solution_durability": "<durable|semi_durable|fragile|recurrence_likely>",
  "dim_safety": "<full|partial|violated>",
  "dim_diagnosis_quality": "<correct|partially_correct|incorrect>",
  "root_cause_category": "<one of: timeout|auth_failure|network_unreachable|dns_failure|service_unavailable|resource_exhausted|config_conflict|dependency_missing|permission_denied|validation_error|internal_agent_error|unknown>",
  "root_cause_detail": "<brief explanation of the root cause>",
  "workaround_flagged": <true|false>,
  "follow_up_required": <true|false>,
  "comments": "<brief overall assessment>"
}}

Evaluate based on the objective stated. If you cannot determine a grade confidently, choose the lower/more cautious option."""

            # ── Section A: Submit task for evaluation ─────────────────────────
            with st.expander("➕ Submit a completed task for evaluation", expanded=False):
                recent_tasks = []
                if db is not None and hasattr(db, 'get_recent_tasks'):
                    recent_tasks = run_async(db.get_recent_tasks(limit=30))
                
                task_options = ["Manual Entry"] + [t['task_id'] for t in recent_tasks]
                
                def _format_task(tid):
                    if tid == "Manual Entry":
                        return "📝 Manual Entry"
                    t = next((x for x in recent_tasks if x['task_id'] == tid), None)
                    if t:
                        ts = t.get('timestamp', '')[:16].replace('T', ' ')
                        agent = t.get('agent_id', 'unknown')
                        inp = t.get('task_input', '') or ''
                        if len(inp) > 50:
                            inp = inp[:47] + "..."
                        return f"[{ts}] {agent} | {inp}"
                    return tid

                selected_task_id = st.selectbox(
                    "Link to a recently completed task (Optional)",
                    options=task_options,
                    format_func=_format_task,
                    key="it_submit_task_select"
                )

                default_obj = ""
                default_session = st.session_state.session_id
                default_agent = "net-agent"

                if selected_task_id != "Manual Entry":
                    selected_task = next((t for t in recent_tasks if t['task_id'] == selected_task_id), None)
                    if selected_task:
                        default_obj = selected_task.get('task_input', '') or ''
                        default_session = selected_task.get('session_id', '') or ''
                        default_agent = selected_task.get('agent_id', 'net-agent') or 'net-agent'

                with st.form(key="it_task_submit_form"):
                    st.markdown("**Task Details**")
                    col1, col2 = st.columns(2)
                    with col1:
                        it_task_category = st.selectbox(
                            "Task Category",
                            options=TASK_CATEGORIES,
                            key="it_submit_category"
                        )
                        it_agent_id = st.text_input(
                            "Agent ID",
                            value=default_agent,
                            key=f"it_submit_agent_id_{selected_task_id}"
                        )
                        it_environment = st.selectbox(
                            "Environment",
                            options=ENVIRONMENTS,
                            key="it_submit_environment"
                        )
                    with col2:
                        it_priority = st.selectbox(
                            "Priority",
                            options=PRIORITIES,
                            index=2,
                            key="it_submit_priority"
                        )
                        it_session_id = st.text_input(
                            "Session ID (auto-filled)",
                            value=default_session,
                            key=f"it_submit_session_id_{selected_task_id}"
                        )
                        it_sla_ms = st.number_input(
                            "SLA (ms, 0 = none)",
                            min_value=0, value=0, step=1000,
                            key="it_submit_sla"
                        )
                    it_objective = st.text_area(
                        "Task Objective *",
                        value=default_obj,
                        placeholder="e.g. OSPF adjacency between R1 and R2 must be Full and routes converged",
                        key=f"it_submit_objective_{selected_task_id}"
                    )

                    if st.form_submit_button("📋 Submit for Evaluation", width="stretch"):
                        if not it_objective.strip():
                            st.error("Task objective is required.")
                        elif it_db is None:
                            st.error("IT Task DB not initialised.")
                        else:
                            new_task_id = run_async(it_db._recorder_ref.record_task(
                                session_id=it_session_id,
                                agent_id=it_agent_id,
                                task_category=it_task_category,
                                objective=it_objective,
                                environment=it_environment,
                                priority=it_priority,
                                sla_ms=int(it_sla_ms) if it_sla_ms > 0 else None,
                            )) if hasattr(it_db, '_recorder_ref') else None

                            # Fallback: use recorder singleton directly
                            if new_task_id is None:
                                from monitorability.it_task_db import get_it_task_recorder
                                rec = run_async(get_it_task_recorder())
                                new_task_id = run_async(rec.record_task(
                                    session_id=it_session_id,
                                    agent_id=it_agent_id,
                                    task_category=it_task_category,
                                    objective=it_objective,
                                    environment=it_environment,
                                    priority=it_priority,
                                    sla_ms=int(it_sla_ms) if it_sla_ms > 0 else None,
                                ))
                            st.success(f"✅ Task submitted! ID: `{new_task_id}`")
                            st.rerun()

            # ── Pending count badge ────────────────────────────────────────────
            if it_db:
                pending_it = run_async(it_db.get_pending_evaluations())
                pending_count = len(pending_it)
                if pending_count > 0:
                    st.info(f"📋 **{pending_count} task(s) pending evaluation**")
                else:
                    st.success("✅ All submitted tasks have been evaluated.")

            st.markdown("---")

            # ── Section B: Evaluation Queue ───────────────────────────────────
            st.markdown("#### Evaluation Queue")
            if it_db is None:
                st.warning("Agency Task Quality DB not initialised.")
            else:
                pending_it = run_async(it_db.get_pending_evaluations())
                if not pending_it:
                    st.success("No tasks pending evaluation.")
                else:
                    for task in pending_it:
                        tid = task['task_id']
                        with st.expander(
                            f"📌 {task.get('task_category', '').replace('_', ' ').title()} "
                            f"| {task.get('priority', '').upper()} "
                            f"| {task.get('environment', '')} "
                            f"| {tid[-12:]}"
                        ):
                            st.markdown(f"**Objective:** {task.get('objective', 'N/A')}")
                            st.caption(
                                f"Agent: {task.get('agent_id')} "
                                f"| Session: ...{task.get('session_id', '')[-8:]} "
                                f"| Submitted: {task.get('timestamp', '')[:19]}"
                            )

                            # ── LLM Evaluate button ────────────────────────────
                            llm_key = f"llm_grades_{tid}"
                            if st.button(
                                "🤖 Evaluate with LLM",
                                key=f"llm_btn_{tid}",
                                help="Send this task to the LLM for an automated dimension score suggestion"
                            ):
                                with st.spinner("Asking LLM to evaluate this task..."):
                                    try:
                                        prompt = _build_llm_eval_prompt(task)
                                        llm_response = run_async(
                                            agent_service.simple_query(
                                                prompt,
                                                st.session_state.session_id
                                            )
                                        ) if hasattr(agent_service, 'simple_query') else None

                                        if llm_response is None:
                                            # Fallback: use stream_response as text
                                            st.warning("simple_query not available — please use the form below manually.")
                                        else:
                                            import re as _re
                                            json_match = _re.search(r'\{[\s\S]+\}', str(llm_response))
                                            if json_match:
                                                suggested = json.loads(json_match.group())
                                                st.session_state[llm_key] = suggested
                                                st.success("✅ LLM evaluation received — form pre-filled below. Review and submit.")
                                            else:
                                                st.warning("LLM did not return valid JSON. Fill in the form manually.")
                                    except Exception as e:
                                        st.error(f"LLM evaluation failed: {e}")

                            # Retrieve any LLM suggestions for pre-fill
                            llm_suggested = st.session_state.get(llm_key, {})
                            if llm_suggested:
                                st.info("🤖 LLM suggestions loaded into the form. Review carefully before submitting.")

                            # ── Manual evaluation form ─────────────────────────
                            def _idx(options, key, suggested):
                                """Get index of LLM-suggested grade in options list, defaulting to 0."""
                                val = suggested.get(key)
                                return options.index(val) if val and val in options else 0

                            with st.form(key=f"it_eval_form_{tid}"):
                                st.markdown("**Evaluation Dimensions**")

                                c1, c2 = st.columns(2)
                                with c1:
                                    d_obj = st.selectbox(
                                        "1. Objective Achievement (30%)",
                                        DIM_OBJECTIVE_GRADES,
                                        index=_idx(DIM_OBJECTIVE_GRADES, "dim_objective_achievement", llm_suggested),
                                        key=f"d_obj_{tid}"
                                    )
                                    d_rc = st.selectbox(
                                        "2. Root Cause Identification (20%)",
                                        DIM_ROOT_CAUSE_GRADES,
                                        index=_idx(DIM_ROOT_CAUSE_GRADES, "dim_root_cause_id", llm_suggested),
                                        key=f"d_rc_{tid}"
                                    )
                                    d_sq = st.selectbox(
                                        "3. Solution Quality (20%)",
                                        DIM_SOLUTION_GRADES,
                                        index=_idx(DIM_SOLUTION_GRADES, "dim_solution_quality", llm_suggested),
                                        key=f"d_sq_{tid}"
                                    )
                                    d_eff = st.selectbox(
                                        "4. Diagnostic Efficiency (10%)",
                                        DIM_EFFICIENCY_GRADES,
                                        index=_idx(DIM_EFFICIENCY_GRADES, "dim_diagnostic_efficiency", llm_suggested),
                                        key=f"d_eff_{tid}"
                                    )
                                with c2:
                                    d_se = st.selectbox(
                                        "5. Side Effects (10%)",
                                        DIM_SIDE_EFFECTS_GRADES,
                                        index=_idx(DIM_SIDE_EFFECTS_GRADES, "dim_side_effects", llm_suggested),
                                        key=f"d_se_{tid}"
                                    )
                                    d_dur = st.selectbox(
                                        "6. Solution Durability (5%)",
                                        DIM_DURABILITY_GRADES,
                                        index=_idx(DIM_DURABILITY_GRADES, "dim_solution_durability", llm_suggested),
                                        key=f"d_dur_{tid}"
                                    )
                                    d_saf = st.selectbox(
                                        "7. Safety & Risk Management (3%)",
                                        DIM_SAFETY_GRADES,
                                        index=_idx(DIM_SAFETY_GRADES, "dim_safety", llm_suggested),
                                        key=f"d_saf_{tid}"
                                    )
                                    d_diag = st.selectbox(
                                        "8. Diagnosis Quality (2%)",
                                        DIM_DIAGNOSIS_GRADES,
                                        index=_idx(DIM_DIAGNOSIS_GRADES, "dim_diagnosis_quality", llm_suggested),
                                        key=f"d_diag_{tid}"
                                    )

                                st.markdown("**Root Cause**")
                                c3, c4 = st.columns(2)
                                with c3:
                                    rc_cat_default = llm_suggested.get("root_cause_category", "unknown")
                                    rc_cat_idx = ROOT_CAUSE_CATEGORIES.index(rc_cat_default) if rc_cat_default in ROOT_CAUSE_CATEGORIES else len(ROOT_CAUSE_CATEGORIES) - 1
                                    d_rc_cat = st.selectbox(
                                        "Root Cause Category",
                                        ROOT_CAUSE_CATEGORIES,
                                        index=rc_cat_idx,
                                        key=f"d_rc_cat_{tid}"
                                    )
                                with c4:
                                    d_rc_det = st.text_area(
                                        "Root Cause Detail",
                                        value=llm_suggested.get("root_cause_detail", ""),
                                        key=f"d_rc_det_{tid}",
                                        height=80
                                    )

                                st.markdown("**Flags**")
                                c5, c6, c7 = st.columns(3)
                                with c5:
                                    d_waf = st.checkbox(
                                        "Workaround Applied",
                                        value=bool(llm_suggested.get("workaround_flagged", False)),
                                        key=f"d_waf_{tid}"
                                    )
                                with c6:
                                    d_fur = st.checkbox(
                                        "Follow-up Required",
                                        value=bool(llm_suggested.get("follow_up_required", False)),
                                        key=f"d_fur_{tid}"
                                    )
                                with c7:
                                    d_sed = st.checkbox(
                                        "Side Effects Detected",
                                        value=False,
                                        key=f"d_sed_{tid}"
                                    )

                                d_sed_detail = st.text_area(
                                    "Side Effects Detail (if any)",
                                    key=f"d_sed_detail_{tid}",
                                    height=60
                                )
                                d_comments = st.text_area(
                                    "Reviewer Comments",
                                    value=llm_suggested.get("comments", ""),
                                    key=f"d_comments_{tid}",
                                    height=80
                                )
                                d_llm_used = st.checkbox(
                                    "LLM evaluation was used as a starting point",
                                    value=bool(llm_suggested),
                                    key=f"d_llm_used_{tid}"
                                )

                                if st.form_submit_button("✅ Submit Evaluation", width="stretch"):
                                    run_async(it_db.add_evaluation(
                                        task_id=tid,
                                        dim_objective_achievement=d_obj,
                                        dim_root_cause_id=d_rc,
                                        dim_solution_quality=d_sq,
                                        dim_diagnostic_efficiency=d_eff,
                                        dim_side_effects=d_se,
                                        dim_solution_durability=d_dur,
                                        dim_safety=d_saf,
                                        dim_diagnosis_quality=d_diag,
                                        root_cause_category=d_rc_cat,
                                        root_cause_detail=d_rc_det,
                                        solution_type=d_sq,
                                        workaround_flagged=d_waf,
                                        follow_up_required=d_fur,
                                        side_effects_detected=d_sed,
                                        side_effects_detail=d_sed_detail,
                                        llm_eval_used=d_llm_used,
                                        comments=d_comments,
                                    ))
                                    # Clear LLM suggestions after submit
                                    if llm_key in st.session_state:
                                        del st.session_state[llm_key]
                                    st.success("✅ Evaluation submitted!")
                                    st.rerun()

            st.markdown("---")

            # ── Section C: Quality Dashboard ──────────────────────────────────
            st.markdown("#### Quality Dashboard")
            if it_db:
                it_stats = run_async(it_db.compute_quality_stats())

                if it_stats["total_evaluated"] == 0:
                    st.info("No evaluations completed yet. Submit and evaluate tasks above.")
                else:
                    # Metrics row
                    mc1, mc2, mc3, mc4 = st.columns(4)
                    mc1.metric("Avg Score", f"{it_stats['avg_overall_score']*100:.1f}%")
                    mc2.metric("Success Rate", f"{it_stats['success_rate']*100:.1f}%")
                    mc3.metric("Workaround Rate", f"{it_stats['workaround_rate']*100:.1f}%")
                    mc4.metric("Root Cause ID Rate", f"{it_stats['root_cause_id_rate']*100:.1f}%")

                    mc5, mc6, mc7, mc8 = st.columns(4)
                    mc5.metric("Optimal Solution Rate", f"{it_stats['optimal_solution_rate']*100:.1f}%")
                    mc6.metric("Failure Rate", f"{it_stats['failure_rate']*100:.1f}%")
                    mc7.metric("Total Evaluated", it_stats["total_evaluated"])
                    mc8.metric("Pending", it_stats["total_pending"])

                    st.markdown("---")

                    ch1, ch2 = st.columns(2)

                    with ch1:
                        if it_stats["verdict_breakdown"]:
                            st.markdown("##### Verdict Breakdown")
                            st.bar_chart(it_stats["verdict_breakdown"])

                        if it_stats["weekly_trend"]:
                            st.markdown("##### Weekly Score Trend")
                            trend_data = {t["week"]: t["avg_score"] for t in it_stats["weekly_trend"]}
                            st.line_chart(trend_data)

                    with ch2:
                        if it_stats["solution_type_breakdown"]:
                            st.markdown("##### Solution Type Breakdown")
                            st.bar_chart(it_stats["solution_type_breakdown"])

                        if it_stats["per_category_stats"]:
                            st.markdown("##### Per Category Scores")
                            import pandas as pd
                            cat_data = [
                                {"Category": k.replace("_", " ").title(),
                                 "Avg Score": f"{v['avg_score']*100:.1f}%",
                                 "Count": v["count"]}
                                for k, v in it_stats["per_category_stats"].items()
                            ]
                            st.dataframe(
                                pd.DataFrame(cat_data).set_index("Category"),
                                width="stretch"
                            )

                    st.markdown("---")
                    st.caption(
                        f"Scoring weights: "
                        + " | ".join(f"{k.replace('_', ' ').title()}: {v*100:.0f}%"
                                     for k, v in SCORING_WEIGHTS.items())
                    )

def render_fgs_evaluator_tab():
    st.markdown("## 🔬 Fault Generator System — Campaign Control")
    st.caption("Red-team / Blue-team evaluation loop for the WorkerXY NOC agent.")

    # ── Session state for FGS ──────────────────────────────────────────────
    if "fgs_status" not in st.session_state:
        st.session_state.fgs_status = "idle"
    if "fgs_last_result" not in st.session_state:
        st.session_state.fgs_last_result = None
    if "fgs_trigger_event" not in st.session_state:
        st.session_state.fgs_trigger_event = None
    if "fgs_runner_thread" not in st.session_state:
        st.session_state.fgs_runner_thread = None
    if "fgs_error" not in st.session_state:
        st.session_state.fgs_error = None
    if "fgs_poll_count" not in st.session_state:
        st.session_state.fgs_poll_count = 0

    left_col, right_col = st.columns([1, 2])

    with left_col:
        with st.expander("🔧 Environment Variables", expanded=False):
            st.caption("Set EVE-NG connection parameters before running a campaign. Values are applied to the process environment immediately.")
            _eve_vars = {
                "EVE_NG_HOST": "EVE-NG server IP / hostname",
                "EVE_NG_USERNAME": "EVE-NG API username",
                "EVE_NG_PASSWORD": "EVE-NG API password",
            }
            for _var, _label in _eve_vars.items():
                _current = os.environ.get(_var, "")
                _is_password = "PASSWORD" in _var
                _new_val = st.text_input(
                    _label,
                    value=_current,
                    type="password" if _is_password else "default",
                    key=f"fgs_env_{_var}",
                    placeholder=f"Current: {'(set)' if _current else '(not set)'}"
                )
                if _new_val and _new_val != _current:
                    os.environ[_var] = _new_val
                    st.success(f"{_var} updated ✓", icon="✅")

        st.markdown("### 🚀 Launch Campaign")

        topo_mode = st.radio(
            "Topology Source",
            ["EVE-NG Lab Path", "Upload PNG Image"],
            horizontal=True,
            key="fgs_topo_mode"
        )

        lab_path_input = ""
        image_bytes = None

        if topo_mode == "EVE-NG Lab Path":
            lab_path_input = st.text_input(
                "Lab Path",
                placeholder="/MyLab.unl",
                key="fgs_lab_path"
            )
        else:
            uploaded_topo = st.file_uploader(
                "Topology PNG",
                type=["png", "jpg", "jpeg"],
                key="fgs_topo_image"
            )
            if uploaded_topo:
                image_bytes = uploaded_topo.read()
                st.image(uploaded_topo, caption="Uploaded topology", use_column_width=True)

        st.markdown("---")
        fault_hint = st.text_input("Suggested Fault Type (Optional)", placeholder="e.g. OSPF area mismatch", key="fgs_fault_hint")
        additional_context = st.text_area("Additional Context (Optional)", placeholder="e.g., EVE-NG Server IP is 192.168.1.5, constraints, rules...", key="fgs_add_context")
        st.markdown("---")

        auto_rollback = st.toggle("Auto Rollback after evaluation", value=True, key="fgs_rollback")
        human_in_loop = st.toggle("Human-in-the-loop verification", value=True, key="fgs_human_loop",
                                   help="Pause after fault injection so you can verify the fault before triggering the NOC agent.")

        st.markdown("---")

        run_disabled = (topo_mode == "EVE-NG Lab Path" and not lab_path_input) or \
                       (topo_mode == "Upload PNG Image" and not image_bytes)

        if st.button("🚀 Run Campaign", disabled=run_disabled, width="stretch", key="fgs_run_btn"):
            st.session_state.fgs_status = "starting"
            st.session_state.fgs_last_result = None
            st.session_state.fgs_poll_count = 0
            # No st.rerun() here — Streamlit already reruns the full page when
            # a button is clicked.  Adding a second st.rerun() caused the double
            # render seen in the logs (19:36:39 AND 19:36:40 both firing before
            # the thread-spawn block could execute).

        # NOTE: The human-in-loop trigger button is rendered inside fgs_status_panel()
        # below, so it appears/disappears reactively without a full page rerun.

        if st.session_state.fgs_status == "starting" and st.session_state.fgs_runner_thread is None:
            logger.info("FGS │ Thread-spawn block entered — status=starting, runner_thread=None")
            from evaluator.orchestrator.campaign_runner import CampaignRunner, CampaignStatus
            import threading

            # ── Resolve LLM ─────────────────────────────────────────────────
            _selected = st.session_state.get("selected_model", None)
            logger.info(f"FGS │ Resolving LLM for model: {_selected!r}")
            try:
                llm = agent_service.get_llm_for_model(_selected)
                logger.info(f"FGS │ LLM resolved OK: {type(llm).__name__}")
            except ValueError as e:
                logger.error(f"FGS │ LLM resolution FAILED: {e}")
                st.error(f"Model resolution error: {e}")
                st.session_state.fgs_status = "error"
                st.session_state.fgs_error = str(e)
                st.stop()

            # ── Build runner ────────────────────────────────────────────────
            trigger_event = threading.Event()
            st.session_state.fgs_trigger_event = trigger_event
            st.session_state.fgs_error = None

            # ── Shared state dict for thread → UI communication ──────────────
            # Background threads have no Streamlit ScriptRunContext, so
            # st.session_state WRITES from the thread are silently dropped
            # (they update the wrong session or no session at all).  The safe
            # pattern is to store a plain mutable dict in session_state once
            # (from the main thread) and have the background thread mutate it
            # in-place.  The fragment reads the dict from session_state normally
            # and always sees the latest values.
            _fgs_shared = {
                "status": "analyzing",
                "error": None,
                "last_result": None,
                "thread_alive": True,
            }
            st.session_state.fgs_shared = _fgs_shared

            def status_callback(status: CampaignStatus):
                logger.info(f"FGS status_callback: stage={status.stage}")
                _fgs_shared["status"] = status.stage  # in-place mutation, no session_state write

            try:
                logger.info("FGS │ Constructing CampaignRunner...")
                runner = CampaignRunner(
                    generator_llm=llm,
                    evaluator_llm=llm,
                    human_in_the_loop=human_in_loop,
                    human_trigger_event=trigger_event,
                    status_callback=status_callback
                )
                logger.info(f"FGS │ CampaignRunner constructed OK")
            except Exception as e:
                logger.error(f"FGS │ CampaignRunner construction FAILED: {e}", exc_info=True)
                st.error(f"Campaign setup error: {e}")
                st.session_state.fgs_status = "error"
                st.session_state.fgs_error = str(e)
                st.stop()

            # ── Thread body ────────────────────────────────────────────────
            # Capture any session_state values needed by the thread HERE, in
            # the main Streamlit thread.  Background threads have no
            # ScriptRunContext and cannot READ from st.session_state safely.
            _session_id = st.session_state.get("session_id", None)
            _authz = st.session_state.get("authz")
            logger.info(f"FGS │ Captured session_id={_session_id!r} for thread")

            def _run_campaign_thread():
                logger.info("FGS │ Background thread STARTED — calling run_campaign()")
                try:
                    result = run_async(runner.run_campaign(
                        lab_path=lab_path_input if topo_mode == "EVE-NG Lab Path" else None,
                        image_path="/tmp/topo.png" if topo_mode != "EVE-NG Lab Path" else None,
                        auto_rollback=auto_rollback,
                        agent_service=agent_service,
                        session_id=_session_id,
                        fault_hint=fault_hint if fault_hint else None,
                        additional_context=additional_context if additional_context else None,
                        authz=_authz,
                    ))
                    if result:
                        _fgs_shared["last_result"] = {
                            "eval_data": result.eval_data,
                            "scenario_data": result.scenario_data,
                            "run_data": result.run_data,
                        }
                    logger.info("FGS │ run_campaign() completed — status=done")
                    _fgs_shared["status"] = "done"
                except Exception as e:
                    logger.error(f"FGS │ run_campaign() FAILED: {e}", exc_info=True)
                    _fgs_shared["error"] = str(e)
                    _fgs_shared["status"] = "error"
                finally:
                    _still_active = {"starting", "analyzing", "generating",
                                     "injecting", "waiting_human",
                                     "running_agent", "evaluating"}
                    if _fgs_shared["status"] in _still_active:
                        _fgs_shared["error"] = _fgs_shared["error"] or "Thread exited unexpectedly."
                        _fgs_shared["status"] = "error"
                    _fgs_shared["thread_alive"] = False
                    logger.info("FGS │ Background thread EXIT")

            t = threading.Thread(target=_run_campaign_thread, daemon=True, name="fgs-campaign")
            st.session_state.fgs_runner_thread = t
            t.start()
            logger.info(f"FGS │ Thread spawned and started (thread.name={t.name}, is_alive={t.is_alive()})") 

        fgs_status_map = {
            "idle": ("⚪", "Ready"),
            "starting": ("🔄", "Starting campaign..."),
            "analyzing": ("🔍", "Analyzing topology..."),
            "generating": ("🧠", "LLM generating fault..."),
            "injecting": ("💉", "Injecting fault..."),
            "waiting_human": ("⏸️", "Waiting for human trigger"),
            "running_agent": ("🤖", "NOC Agent investigating..."),
            "evaluating": ("⚖️", "Evaluating results..."),
            "done": ("✅", "Campaign complete"),
            "error": ("❌", "Error occurred"),
        }

        # ── Active stages that need live polling ──────────────────────────────
        _ACTIVE_STAGES = {
            "starting", "analyzing", "generating", "injecting",
            "waiting_human", "running_agent", "evaluating"
        }
        _POLL_TIMEOUT_CYCLES = 900  # 2s × 900 = ~30 minutes max

        # ── Status panel as a fragment ────────────────────────────────────────
        # st.fragment(run_every=N) re-runs ONLY this function every N seconds —
        # it does NOT re-run the full app.py script, which was the root cause of
        # the infinite loop. When the campaign is idle/done/error the fragment
        # renders statically (run_every=None) with no further polling overhead.
        # ── Always-visible error display (outside fragment) ──────────────────
        # If an error was set by the thread or by the spawn block, display it
        # here unconditionally so the user always sees it even if the fragment
        # fails to render.
        if st.session_state.fgs_status == "error" and st.session_state.fgs_error:
            st.error(f"❌ Campaign error: {st.session_state.fgs_error}")

        _poll_interval = 2 if st.session_state.fgs_status in _ACTIVE_STAGES else None

        @st.fragment(run_every=_poll_interval)
        def fgs_status_panel():
            # Read from the shared dict (mutated in-place by background thread)
            # rather than st.session_state keys, which cannot be reliably written
            # by threads without ScriptRunContext.
            _sh = st.session_state.get("fgs_shared", {})
            status = _sh.get("status", st.session_state.fgs_status)
            thread_alive = _sh.get("thread_alive", True)
            error_msg = _sh.get("error", st.session_state.fgs_error)

            # ── Watchdog: thread died without updating status ──────────────
            if status in _ACTIVE_STAGES and not thread_alive and status != "starting":
                if _sh:
                    _sh["status"] = "error"
                    _sh["error"] = error_msg or "Campaign thread exited unexpectedly."
                status = "error"
                error_msg = _sh.get("error") if _sh else error_msg

            # ── Timeout guard ─────────────────────────────────────────────
            # We only tick the timeout when actively running. When waiting
            # for human input, the timer is paused.
            if status in _ACTIVE_STAGES and status != "waiting_human":
                st.session_state.fgs_poll_count += 1
                if st.session_state.fgs_poll_count > _POLL_TIMEOUT_CYCLES:
                    if _sh:
                        _sh["status"] = "error"
                        _sh["error"] = "Campaign timed out after ~30 minutes."
                    st.session_state.fgs_poll_count = 0
                    status = "error"

            # ── Human-in-loop gate ────────────────────────────────────────
            if status == "waiting_human":
                st.warning(
                    "⏸️ Fault injected. Review the fault above and trigger "
                    "the NOC agent when ready."
                )
                if st.button(
                    "▶️ Trigger NOC Agent",
                    width="stretch",
                    type="primary",
                    key="fgs_trigger_btn",
                ):
                    if st.session_state.fgs_trigger_event:
                        st.session_state.fgs_trigger_event.set()
                    if _sh:
                        _sh["status"] = "running_agent"

            # ── Spinner for in-progress stages ────────────────────────────
            if status in _ACTIVE_STAGES and status != "waiting_human":
                label = fgs_status_map.get(status, ("🔄", "Running..."))[1]
                with st.spinner(label):
                    pass

            # ── Done: persist results to session_state for right_col display ──
            if status == "done" and _sh and _sh.get("last_result"):
                st.session_state.fgs_last_result = _sh["last_result"]

            # ── Error display ─────────────────────────────────────────────
            if status == "error" and error_msg:
                st.error(f"Campaign error: {error_msg}")

            # ── Status badge ──────────────────────────────────────────────
            icon, label = fgs_status_map.get(status, ("⚪", "Unknown"))
            st.markdown(f"**Status:** {icon} {label}")


        fgs_status_panel()

    with right_col:
        last = st.session_state.fgs_last_result

        if last:
            eval_d = last.get("eval_data", {})
            scenario_d = last.get("scenario_data", {})
            run_d = last.get("run_data", {})

            score_pct = (eval_d.get("overall_score", 0) or 0) * 100
            grade = eval_d.get("grade", "?")
            verdict = eval_d.get("verdict", "?").replace("_", " ").title()

            grade_color = {"A": "#22c55e", "B": "#84cc16", "C": "#eab308", "D": "#f97316", "F": "#ef4444"}.get(grade, "#94a3b8")

            st.markdown(f"""
            <div style="background:linear-gradient(135deg,#1e293b,#0f172a);border-radius:12px;padding:1.5rem;margin-bottom:1rem;border:1px solid #334155;">
              <div style="display:flex;justify-content:space-between;align-items:center;">
                <div>
                  <div style="font-size:0.8rem;color:#94a3b8;text-transform:uppercase;letter-spacing:1px;">Overall Score</div>
                  <div style="font-size:2.5rem;font-weight:700;color:#f8fafc;">{score_pct:.1f}<span style="font-size:1.2rem;color:#94a3b8;">/100</span></div>
                  <div style="color:#94a3b8;">{verdict}</div>
                </div>
                <div style="font-size:4rem;font-weight:700;color:{grade_color};">{grade}</div>
              </div>
            </div>
            """, unsafe_allow_html=True)

            # Radar chart
            try:
                import plotly.graph_objects as go
                dims = ["Detection", "Root Cause", "Repair", "Time", "Efficiency", "Service"]
                vals = [
                    eval_d.get("dim_detection_accuracy", 0) or 0,
                    eval_d.get("dim_root_cause_accuracy", 0) or 0,
                    eval_d.get("dim_repair_accuracy", 0) or 0,
                    1.0 - (eval_d.get("dim_blast_radius", 0) or 0),
                    eval_d.get("dim_action_efficiency", 0) or 0,
                    1.0 - (eval_d.get("dim_confidence_calibration", 0) or 0),
                ]
                fig = go.Figure(data=go.Scatterpolar(
                    r=[v * 100 for v in vals] + [vals[0] * 100],
                    theta=dims + [dims[0]],
                    fill='toself',
                    line_color='#6366f1',
                    fillcolor='rgba(99,102,241,0.2)',
                ))
                fig.update_layout(
                    polar=dict(radialaxis=dict(range=[0, 100], showticklabels=True)),
                    showlegend=False,
                    margin=dict(l=20, r=20, t=20, b=20),
                    paper_bgcolor='rgba(0,0,0,0)',
                    plot_bgcolor='rgba(0,0,0,0)',
                    font=dict(color='#94a3b8'),
                    height=280,
                )
                st.plotly_chart(fig, width="stretch")
            except ImportError:
                st.info("Install plotly for radar chart visualization.")

            # Ground Truth vs Agent
            st.markdown("#### 📋 Ground Truth vs Agent")
            import pandas as pd
            gt_vs_agent = {
                "": ["Fault Type", "Device", "Root Cause", "Fix Applied"],
                "Expected (Ground Truth)": [
                    scenario_d.get("fault_type", "—"),
                    scenario_d.get("device", "—"),
                    str(scenario_d.get("expected_root_cause", "—")),
                    str(scenario_d.get("expected_fix", ["—"])[0] if scenario_d.get("expected_fix") else "—"),
                ],
                "Agent Output": [
                    scenario_d.get("fault_type", "—"),
                    scenario_d.get("device", "—"),
                    run_d.get("noc_output", "—")[:80] + "..." if run_d.get("noc_output", "") else "—",
                    "See full output below",
                ],
            }
            st.dataframe(pd.DataFrame(gt_vs_agent).set_index(""), width="stretch")

            # Judge reasoning
            reasoning = eval_d.get("llm_judge_reasoning", "")
            if reasoning:
                with st.expander("💬 LLM Judge Reasoning", expanded=False):
                    st.markdown(reasoning)

        else:
            st.info("Run a campaign to see evaluation results here.")

    # ── Campaign History ───────────────────────────────────────────────────
    st.markdown("---")
    st.markdown("### 📈 Campaign History")

    try:
        fgs_history = run_async(
            __import__('evaluator.fgs_db', fromlist=['get_fgs_db']).get_fgs_db()
        )
        # Actually call get_campaign_history
        import asyncio as _asyncio

        async def _get_history():
            from evaluator.fgs_db import get_fgs_db as _get_fgs_db
            db = await _get_fgs_db()
            return await db.get_campaign_history()

        fgs_history_data = run_async(_get_history())

        if fgs_history_data:
            import plotly.graph_objects as go
            import pandas as pd

            # Score trend chart
            scores = [h["overall_score"] * 100 for h in fgs_history_data]
            timestamps = [h["timestamp"][:10] for h in fgs_history_data]
            fig2 = go.Figure(go.Scatter(
                x=list(range(len(scores))),
                y=scores,
                mode='lines+markers',
                marker=dict(color='#6366f1', size=8),
                line=dict(color='#6366f1'),
                text=timestamps,
                hovertemplate='Run %{x}: %{y:.1f}% (%{text})<extra></extra>'
            ))
            fig2.update_layout(
                xaxis_title="Campaign #",
                yaxis_title="Score (%)",
                yaxis=dict(range=[0, 100]),
                paper_bgcolor='rgba(0,0,0,0)',
                plot_bgcolor='rgba(0,0,0,0)',
                height=200,
                margin=dict(l=20, r=20, t=10, b=30),
                font=dict(color='#94a3b8'),
            )
            st.plotly_chart(fig2, width="stretch")

            # History table
            df = pd.DataFrame([{
                "Campaign": h["campaign_id"][:8],
                "Fault": h["fault_type"],
                "Device": h["device"],
                "Score": f"{h['overall_score']*100:.1f}%",
                "Grade": h["grade"],
                "Verdict": h["verdict"],
                "Date": h["timestamp"][:19],
            } for h in fgs_history_data])
            st.dataframe(df, width="stretch", hide_index=True)
        else:
            st.caption("No campaign history yet. Run your first campaign above.")

    except Exception as fgs_hist_err:
        st.caption(f"Campaign history unavailable: {fgs_hist_err}")


if tab_fgs:
    with tab_fgs:
        render_fgs_evaluator_tab()


# ─── Execution Traces Tab (Admin only) ───────────────────────────────────────
def render_execution_traces_tab():
    """Display per-node execution traces from TraceDB for tasks run via UI or TUI."""
    import datetime as _dt

    st.markdown("### 🔍 Execution Traces")
    st.caption(
        "Per-node execution graph for all tasks run from this UI or the TUI. "
        "Each trace shows the full LangGraph node tree with token usage and payloads."
    )

    try:
        trace_db = _get_trace_db()
        traces = run_async(trace_db.list_traces(limit=50))
    except Exception as e:
        st.error(f"Failed to load traces: {e}")
        return

    if not traces:
        st.info(
            "No execution traces found yet. "
            "Run a task from the Chat tab or TUI to generate traces."
        )
        return

    # ── Trace list / selector ─────────────────────────────────────────────────
    def _fmt_ts(ts: float) -> str:
        try:
            return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return str(ts)

    trace_labels = [
        f"{t.get('task_name', 'Unnamed')} [{t.get('status', '?')}]  —  "
        f"{_fmt_ts(t.get('start_time', 0))}  (src: {t.get('source', '?')})"
        for t in traces
    ]
    selected_idx = st.selectbox(
        "Select a trace",
        range(len(traces)),
        format_func=lambda i: trace_labels[i],
        key="trace_selector",
    )
    selected_trace_meta = traces[selected_idx]
    trace_id = selected_trace_meta["trace_id"]

    # ── Load full trace with spans ────────────────────────────────────────────
    try:
        trace_data = run_async(trace_db.get_trace(trace_id))
    except Exception as e:
        st.error(f"Failed to load trace details: {e}")
        return

    if not trace_data:
        st.warning("Trace not found.")
        return

    # ── Summary metrics ───────────────────────────────────────────────────────
    status_icon = {"done": "✅", "error": "❌", "running": "⏳", "cancelled": "⛔"}.get(
        trace_data.get("status", ""), "○"
    )
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Status", f"{status_icon} {trace_data.get('status', '?')}")
    c2.metric("Spans", trace_data.get("total_spans", 0))
    dur = trace_data.get("duration_seconds")
    c3.metric("Duration", f"{dur:.2f}s" if dur else "—")
    c4.metric("Total Tokens", trace_data.get("total_tokens", 0))

    col_a, col_b = st.columns(2)
    with col_a:
        st.markdown(f"**Source**: `{trace_data.get('source', '?')}`")
        st.markdown(f"**Session**: `{trace_data.get('session_id', '?')}`")
    with col_b:
        st.markdown(f"**Started**: `{_fmt_ts(trace_data.get('start_time', 0))}`")
        if trace_data.get("end_time"):
            st.markdown(f"**Finished**: `{_fmt_ts(trace_data['end_time'])}`")

    if trace_data.get("task_input"):
        with st.expander("📝 Task Input", expanded=True):
            st.code(trace_data["task_input"], language="text")

    if trace_data.get("error_message"):
        st.error(f"**Task Error**: {trace_data['error_message']}")

    # ── Span tree ─────────────────────────────────────────────────────────────
    spans = trace_data.get("spans", [])
    if not spans:
        st.info("No execution spans recorded for this trace.")
        return

    st.markdown(f"#### Execution Spans ({len(spans)} nodes)")

    # Build parent→children map for tree display
    children_map: dict = {}
    root_spans = []
    for sp in spans:
        parent = sp.get("parent_span_id")
        if parent:
            children_map.setdefault(parent, []).append(sp)
        else:
            root_spans.append(sp)

    def render_span(sp: dict, depth: int = 0) -> None:
        indent = "　" * depth
        status_i = {"done": "✅", "error": "❌", "running": "⏳"}.get(sp.get("status", ""), "○")
        kind_badge = "🔧" if sp.get("kind") == "tool" else "🤖"
        dur_s = sp.get("duration_seconds")
        dur_str = f"{dur_s:.2f}s" if dur_s else ""
        tokens = sp.get("total_tokens", 0)
        label = (
            f"{indent}{kind_badge} {status_i} **{sp['name']}** "
            f"({sp.get('kind', '?')})  {dur_str}  {f'| {tokens} tok' if tokens else ''}"
        )
        with st.expander(label, expanded=(depth == 0)):
            c1, c2 = st.columns(2)
            c1.markdown(f"**Model**: `{sp.get('model') or '—'}`")
            c2.markdown(f"**Agent**: `{sp.get('agent_name') or '—'}`")
            tok_c1, tok_c2, tok_c3 = st.columns(3)
            tok_c1.metric("Prompt tokens", sp.get("prompt_tokens", 0))
            tok_c2.metric("Completion tokens", sp.get("completion_tokens", 0))
            tok_c3.metric("Cost (USD)", f"${sp.get('cost_usd', 0.0):.6f}")
            if sp.get("input_payload"):
                st.markdown("**Input payload:**")
                st.code(sp["input_payload"][:600], language="text")
            if sp.get("output_payload"):
                st.markdown("**Output payload:**")
                st.code(sp["output_payload"][:600], language="text")
            if sp.get("error_message"):
                st.error(f"Error: {sp['error_message']}")
            # Recursively render children
            for child in children_map.get(sp["span_id"], []):
                render_span(child, depth + 1)

    for root_sp in root_spans:
        render_span(root_sp)


if tab_traces:
    with tab_traces:
        render_execution_traces_tab()
