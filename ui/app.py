import streamlit as st
import time
from datetime import datetime
import asyncio
import sys
from pathlib import Path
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

# Add parent directory to path for imports
sys.path.append(str(Path(__file__).parent.parent))

# Initialize credentials early so aliases are loaded
from utils.credentials_helper import get_helper
get_helper(use_vault=False)

from services.agent_service import AgentService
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


@st.cache_resource
def start_voice_server(_agent_service):
    """Start the aiohttp voice WebSocket server as a daemon thread (once)."""
    import threading
    from ui.voice_server import run_server

    def _run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(run_server(_agent_service))
        except Exception as e:
            logger.error(f"Voice server crashed: {e}", exc_info=True)

    t = threading.Thread(target=_run, daemon=True, name="voice-server")
    t.start()
    logger.info("Voice server daemon thread started on ws://localhost:8765")
    return t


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


# Initialize AgentService
logger.info("Getting agent service...")
agent_service = get_agent_service()
logger.info(f"Agent service retrieved: {agent_service is not None}")

# Initialize agent on first run
if 'agent_initialized' not in st.session_state:
    logger.info("First run - initializing agent")
    with st.spinner("Initializing AI Agent..."):
        try:
            logger.info("Calling agent_service.initialize()...")
            run_async(agent_service.initialize())
            st.session_state.agent_initialized = True
            logger.info("Agent initialized successfully!")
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


# Initialize session state
if 'session_id' not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())
if 'selected_model' not in st.session_state:
    st.session_state.selected_model = agent_service.get_default_models()['main_model']
if 'selected_subagent_model' not in st.session_state:
    st.session_state.selected_subagent_model = agent_service.get_default_models().get('subagent_model', agent_service.get_available_models()[0] if agent_service.get_available_models() else None)
if 'uploaded_docs' not in st.session_state:
    st.session_state.uploaded_docs = []
if 'uploaded_diagrams' not in st.session_state:
    st.session_state.uploaded_diagrams = []
if 'show_new_task_dialog' not in st.session_state:
    st.session_state.show_new_task_dialog = False
if 'voice_helper' not in st.session_state:
    st.session_state.voice_helper = None
if 'voice_thread' not in st.session_state:
    st.session_state.voice_thread = None
# Automata: tracks NLP-parsed values for the add-task form
if 'automata_nlp_input' not in st.session_state:
    st.session_state.automata_nlp_input = ""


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
        if st.button("💾 Save & New", use_container_width=True):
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
        if st.button("🗑️ Discard & New", use_container_width=True):
            # Delete from disk and memory
            run_async(agent_service.delete_saved_session(st.session_state.session_id))
            st.session_state.session_id = str(uuid.uuid4())
            st.session_state.uploaded_docs = []
            st.session_state.uploaded_diagrams = []
            st.rerun()
            
    with col3:
        if st.button("✖️ Cancel", use_container_width=True):
            st.rerun()

@st.dialog("Skill Editor")
def add_skill_dialog(existing_name=None, existing_content=""):
    st.write("Create or edit a skill adhering to the AgentSkills.io specification.")
    
    # Parse existing content
    frontmatter = {}
    markdown_body = ""
    if existing_content:
        # Check if it has yaml frontmatter
        if existing_content.startswith("---\n"):
            parts = existing_content.split("---\n", 2)
            if len(parts) >= 3:
                try:
                    frontmatter = yaml.safe_load(parts[1]) or {}
                    markdown_body = parts[2]
                except Exception as e:
                    st.error(f"Error parsing frontmatter: {e}")
                    markdown_body = existing_content
            else:
                markdown_body = existing_content
        else:
            markdown_body = existing_content
            
    # Default values from frontmatter
    desc_val = frontmatter.get("description", "")
    license_val = frontmatter.get("license", "")
    comp_val = frontmatter.get("compatibility", "")
    tools_val = frontmatter.get("allowed-tools", "")
    
    meta = frontmatter.get("metadata", {})
    author_val = meta.get("author", "")
    version_val = meta.get("version", "1.0.0")

    skill_name = st.text_input("Skill Name *", value=existing_name if existing_name else "", disabled=bool(existing_name), help="This will be the folder name, e.g. network-facts")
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
    
    if st.button("Save Skill", use_container_width=True):
        if not skill_name or not description or not skill_content:
            st.error("Name, Description, and Markdown Body are mandatory fields.")
        else:
            # Reconstruct frontmatter
            new_frontmatter = {
                "name": skill_name,
                "description": description
            }
            if license_input:
                new_frontmatter["license"] = license_input
            if compatibility:
                new_frontmatter["compatibility"] = compatibility
            
            # always keep old metadata if exists, then update
            new_meta = meta.copy()
            if author:
                new_meta["author"] = author
            if version:
                new_meta["version"] = version
                
            new_meta["last-updated"] = datetime.now().strftime("%Y-%m-%d")
            
            new_frontmatter["metadata"] = new_meta
            
            if allowed_tools:
                new_frontmatter["allowed-tools"] = allowed_tools
                
            yaml_str = yaml.dump(new_frontmatter, sort_keys=False)
            
            final_content = f"---\n{yaml_str}---\n{skill_content}"
            
            skill_path = SKILLS_DIR / skill_name
            skill_path.mkdir(parents=True, exist_ok=True)
            with open(skill_path / 'SKILL.md', 'w') as f:
                f.write(final_content)
            st.success(f"Skill '{skill_name}' saved successfully!")
            time.sleep(1)
            st.rerun()

@st.dialog("Subagent Editor")
def add_subagent_dialog(existing_data=None):
    st.write("Create or edit a subagent")
    
    if existing_data is None:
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
    
    if st.button("Save Subagent", use_container_width=True):
        if agent_name:
            subagent_data = {
                "name": agent_name,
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

# Sidebar
with st.sidebar:
    st.title("🤖 Network AI Assistant")
    st.markdown("---")

    # Model selection
    st.subheader("⚙️ Model Selection")
    available_models = agent_service.get_available_models()
    selected_model = st.selectbox(
        "Main Model",
        options=available_models,
        index=available_models.index(st.session_state.selected_model) if st.session_state.selected_model in available_models else 0,
        help="Select the AI model to use for main agent"
    )
    
    selected_subagent_model = st.selectbox(
        "Subagent Model",
        options=available_models,
        index=available_models.index(st.session_state.selected_subagent_model) if st.session_state.selected_subagent_model in available_models else 0,
        help="Select the AI model to use for subagents (e.g. browser agent)"
    )
    
    # Re-initialize agent if models have changed
    models_changed = False
    if selected_model != st.session_state.selected_model:
        st.session_state.selected_model = selected_model
        models_changed = True
        
    if selected_subagent_model != st.session_state.selected_subagent_model:
        st.session_state.selected_subagent_model = selected_subagent_model
        models_changed = True
        
    if models_changed:
        with st.spinner("Re-initializing agent with new models..."):
            try:
                run_async(agent_service.initialize(
                    main_model=st.session_state.selected_model,
                    subagent_model=st.session_state.selected_subagent_model
                ))
                st.success("Agent models updated!")
            except Exception as e:
                st.error(f"Failed to update models: {str(e)}")
                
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

    st.subheader("🎙️ Voice Settings")
    voice_model = st.selectbox(
        "Voice Model",
        options=["models/gemini-3.1-flash-live-preview", "models/gemini-2.0-flash-exp"],
        index=0,
        help="Select the model for real-time voice interaction"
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
    st.caption("Real-time bidirectional voice chat powered by Gemini Live.")
    try:
        # st.context.headers["host"] contains the IP/hostname the browser used
        # to reach Streamlit (e.g. "192.168.1.50:8501") — strip the port.
        _raw_host = st.context.headers.get("host", "localhost")
        _server_host = _raw_host.split(":")[0]
    except Exception:
        _server_host = "localhost"
    voice_url = f"http://{_server_host}:8765?session={st.session_state.session_id}"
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
    if st.button("🆕 New Task", use_container_width=True):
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
    
    saved_sessions = run_async(agent_service.list_saved_sessions())
    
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
                if st.button("🔄 Switch", use_container_width=True):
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
                if st.button("🗑️ Delete", use_container_width=True):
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

# Create main tabs
tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8, tab9 = st.tabs([
    "💬 Chat", "⏱️ Automata", "📦 Artifacts", "📡 Stream Logs",
    "⚠️ Errors", "🤖 A2A Agents", "🛠️ Skills", "🤖 Subagents", "📊 Monitorability"
])

with tab1:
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
        send_button = st.button("Send 📤", use_container_width=True)
        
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
                            user_input,
                            st.session_state.session_id,
                            st.session_state.selected_model
                        ):
                            chunk_count += 1
                            logger.info(f"UI received chunk #{chunk_count}, type: {chunk.get('type')}")

                            if chunk["type"] == "model" and chunk["content"]:
                                response_data["content"] += chunk["content"]
                                response_placeholder.markdown(response_data["content"] + "▌")
                                logger.debug(f"Updated UI with model content: {chunk['content'][:50]}...")

                            elif chunk["type"] == "tool":
                                tool_name = chunk.get("metadata", {}).get("tool_name", "unknown")
                                logger.info(f"Tool call displayed: {tool_name}")
                                st.write(f"🔧 Using tool: {tool_name}")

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

with tab2:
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
                use_container_width=True,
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
                use_container_width=True,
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
                        if st.button("⏹ Stop", key=f"auto_stop_{_tid}", use_container_width=True):
                            agent_service.automata_stop_task(_tid)
                            st.rerun()
                    else:
                        if st.button("▶️ Resume", key=f"auto_resume_{_tid}", use_container_width=True):
                            agent_service.automata_resume_task(_tid)
                            st.rerun()
                with btn_c2:
                    if st.button("🗑️ Remove", key=f"auto_remove_{_tid}", use_container_width=True):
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
                    if st.button("⟳ Update", key=f"auto_upd_btn_{_tid}", use_container_width=True):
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

with tab3:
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

with tab4:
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

with tab5:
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

with tab6:
    # A2A Agents view
    st.markdown("### Agent-to-Agent Network")
    
    col1, col2 = st.columns([4, 1])
    with col1:
        st.caption("Discover and communicate with specialized remote agents")
    with col2:
        if st.button("🔄 Refresh", key="refresh_a2a", use_container_width=True):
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

with tab7:
    # Skills view
    st.markdown("### Agent Skills")
    
    col1, col2 = st.columns([4, 1])
    with col1:
        st.caption("Manage skills conforming to the AgentSkills.io specification")
    with col2:
        if st.button("➕ Add New Skill", use_container_width=True):
            add_skill_dialog()
            
    st.markdown("---")
    
    if SKILLS_DIR.exists() and SKILLS_DIR.is_dir():
        skill_dirs = [d for d in SKILLS_DIR.iterdir() if d.is_dir()]
        
        if not skill_dirs:
            st.info("No skills found. Click 'Add New Skill' to create one.")
        else:
            for skill_dir in skill_dirs:
                skill_file = skill_dir / 'SKILL.md'
                if skill_file.exists():
                    with st.expander(f"🛠️ {skill_dir.name}"):
                        try:
                            content = skill_file.read_text()
                            st.markdown(content)
                            if st.button("✏️ Edit Skill", key=f"edit_skill_{skill_dir.name}"):
                                add_skill_dialog(existing_name=skill_dir.name, existing_content=content)
                        except Exception as e:
                            st.error(f"Error reading skill file: {e}")
                else:
                    with st.expander(f"🛠️ {skill_dir.name} (Incomplete)"):
                        st.warning(f"Missing SKILL.md in {skill_dir}")
    else:
        st.info("Skills directory not found. It will be created when you add a skill.")

with tab8:
    st.markdown("### Subagents")
    
    col1, col2, col3 = st.columns([3, 1, 1])
    with col1:
        st.caption("Manage subagents")
    with col2:
        if st.button("➕ Add New Subagent", use_container_width=True):
            add_subagent_dialog()
    with col3:
        if st.button("🔄 Reload Main Agent", use_container_width=True):
            with st.spinner("Reloading main agent..."):
                try:
                    run_async(agent_service.initialize(
                        main_model=st.session_state.selected_model,
                        subagent_model=st.session_state.selected_subagent_model
                    ))
                    st.success("Main agent reloaded successfully!")
                except Exception as e:
                    st.error(f"Failed to reload agent: {str(e)}")
            
    st.markdown("---")
    
    if SUBAGENTS_DIR.exists() and SUBAGENTS_DIR.is_dir():
        subagent_dirs = [d for d in SUBAGENTS_DIR.iterdir() if d.is_dir()]
        
        if not subagent_dirs:
            st.info("No subagents found. Click 'Add New Subagent' to create one.")
        else:
            for subagent_dir in subagent_dirs:
                agent_file = subagent_dir / 'agent.json'
                if agent_file.exists():
                    try:
                        with open(agent_file, 'r') as f:
                            agent_data = json.load(f)
                        
                        enabled_status = "🟢" if agent_data.get("enabled") else "🔴"
                        with st.expander(f"{enabled_status} {agent_data.get('name', subagent_dir.name)}"):
                            st.json(agent_data)
                            if st.button("✏️ Edit Subagent", key=f"edit_subagent_{subagent_dir.name}"):
                                add_subagent_dialog(existing_data=agent_data)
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

with tab9:
    from monitorability.monitorability_config import monitorability_enabled
    st.markdown("### 📊 Monitorability")
    if not monitorability_enabled():
        st.warning("⏸️ Monitorability recording is currently paused. Enable it from the sidebar to record new task outcomes.")
    
    @st.cache_resource
    def init_monitorability_dbs():
        from monitorability.accuracy_recorder import get_recorder, get_db
        from monitorability.efficiency_recorder import get_efficiency_recorder, get_efficiency_db
        
        # Actively force the creation of the _db_singleton objects
        run_async(get_recorder())
        run_async(get_efficiency_recorder())
        
        return get_db(), get_efficiency_db()

    db, eff_db = init_monitorability_dbs()
    if not db:
        st.info("No recorded data found yet. Please complete a task with Monitorability enabled.")
    else:
        sub1, sub2, sub3, sub4 = st.tabs(["🔍 Review Queue", "📈 Accuracy Dashboard", "🔧 Confidence Calibration", "⏱️ Efficiency Dashboard"])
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