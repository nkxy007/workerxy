import asyncio
import argparse
import sys
import os
from pathlib import Path
from net_deepagent_cli.config import AgentConfig
from net_deepagent_cli.ui import TerminalUI
from net_deepagent_cli.agent import create_cli_agent
from net_deepagent_cli.loop import interactive_loop
from warnings import filterwarnings
filterwarnings("ignore")
def get_version() -> str:
    """Safely extract version from installed package or local pyproject.toml."""
    try:
        from importlib.metadata import version, PackageNotFoundError
        return version("workerxy")
    except Exception:
        pass

    try:
        import tomllib
        from pathlib import Path
        
        root_dir = Path(__file__).resolve().parent.parent
        pyproject_path = root_dir / "pyproject.toml"
        
        if pyproject_path.exists():
            with pyproject_path.open("rb") as f:
                data = tomllib.load(f)
                return data.get("project", {}).get("version", "unknown")
    except Exception:
        pass
        
    return "unknown"

async def run_cli():
    """Main CLI entry point logic"""
    parser = argparse.ArgumentParser(prog="workerxy", description="Net DeepAgent CLI - A powerful terminal interface for network automation.")
    parser.add_argument("--version", action="version", version=f"workerxy {get_version()}")
    
    from net_deepagent import AVAILABLE_MODELS
    model_hints = (
        f"Available standard models: {', '.join(AVAILABLE_MODELS.keys())}. "
        "Dynamic pattern: '<provider>__<model>[__<effort>]' (e.g. 'deepseek__deepseek-v4-flash__medium'). "
        "Dynamic prefixes: 'airgap-*', 'ollama-*', 'proxied-<model>'. "
        "Use --llm-proxy-base-url and optionally --llm-proxy-no-verify for proxied-* models."
    )
    
    parser.add_argument("--agent", default="net-agent", help="Agent name (used for history and config)")
    parser.add_argument("--model", default="gpt-5.6-terra-medium", help=f"Main model to use. {model_hints}")
    parser.add_argument("--subagent-model", default="gpt-5.6-terra-medium", help=f"Subagent model to use. {model_hints}")
    parser.add_argument("--design-model", default="gpt-5.1", help=f"Design model to use. {model_hints}")
    parser.add_argument("--vision-model", default=os.getenv("VISION_MODEL", "gemini-3.5-flash"), help=f"Vision/multimodal model to use for diagram reading and visual interpretation. {model_hints}")
    parser.add_argument("--drift-model", default=os.getenv("DRIFT_LLM", "gpt-5.6-terra-medium"), help=f"Model to use for context drift detection. {model_hints}")
    parser.add_argument("--embedding-model", default=os.getenv("EMBEDDING_MODEL", "text-embedding-3-small"), help=f"Model to use for embeddings. {model_hints}")
    parser.add_argument("--mcp-server-url", default=None, help="Optional runtime-injected MCP server URL")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve all tool calls")
    parser.add_argument("--automatic-context-detection", action="store_true", help="Proactively detect topic drift")
    parser.add_argument("--association-window", type=int, default=5, help="Lookback window for past session association in days")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "NOTICE", "WARNING", "ERROR", "CRITICAL"], help="Set the log level for file logging")
    parser.add_argument("--monitor", default=None, choices=["DEBUG", "INFO", "NOTICE", "WARNING", "ERROR", "CRITICAL"], help="Set the log level for screen/console output only (default: matches --log-level)")
    parser.add_argument("--hashicorp", action="store_true", help="Use HashiCorp Vault for credentials")
    parser.add_argument("--monitorability", action="store_true", help="Enable monitorability tracking (accuracy & efficiency recording)")
    parser.add_argument(
        "--llm-proxy-base-url",
        default=None,
        help="Base URL of the LLM proxy/gateway (e.g. https://api.portkey.ai/v1). "
             "Required when using proxied-* models. Overrides LLM_PROXY_BASE_URL env var.",
    )
    parser.add_argument(
        "--llm-proxy-no-verify",
        action="store_true",
        default=False,
        help="Disable SSL certificate verification for the LLM proxy. "
             "Use this when the proxy uses self-signed certificates (e.g. Portkey in an air-gapped network).",
    )
    parser.add_argument("--multi-user", action="store_true", help="Enable RBAC multi-user mode with login prompt")
    parser.add_argument("--router-enabled", action="store_true", help="Enable the Dynamic Model Router (Phase 1). Overrides static model selections.")
    parser.add_argument("--intelligent-analyzer", action="store_true", help="Enable the LLM-based intelligent request analyzer (Phase 2). Requires --router-enabled.")
    parser.add_argument(
        "--analyzer-strategy",
        choices=["existing_heuristic", "existing_llm", "openai_decisions"],
        default=None,
        help="Router analyzer strategy. Omit to preserve --intelligent-analyzer behavior.",
    )
    parser.add_argument("--decisions-timeout-ms", type=int, default=5000, help="OpenAI Decisions timeout in milliseconds.")
    parser.add_argument("--decisions-confidence-threshold", type=float, default=0.70, help="Minimum accepted Decisions confidence.")
    parser.add_argument("--decisions-input-character-limit", type=int, default=16000, help="Maximum canonical Decisions input size.")
    parser.add_argument(
        "--decisions-fallback-strategy",
        choices=["existing_heuristic", "existing_llm"],
        default="existing_heuristic",
        help="Single fallback used when the Decisions response is unusable.",
    )
    parser.add_argument("--analyzer-model", type=str, help="Override the default model used for the intelligent analyzer.")
    parser.add_argument("--intelligent-evaluator", action="store_true", help="Enable the LLM-based intelligent confidence evaluator (Phase 3). Requires --router-enabled.")
    parser.add_argument("--evaluator-model", type=str, help="Override the default model used for the intelligent evaluator.")
    parser.add_argument("--history-feedback", action="store_true", help="Enable routing history persistence and feedback-based model scoring (Phase 4). Requires --router-enabled.")
    
    bias_group = parser.add_mutually_exclusive_group()
    bias_group.add_argument("--fast", action="store_true", help="Routing Bias: Prioritize latency/speed over cost and capabilities")
    bias_group.add_argument("--cost", action="store_true", help="Routing Bias: Prioritize the absolute cheapest model that meets requirements")
    bias_group.add_argument("--intelligence", action="store_true", help="Routing Bias: Prioritize the most capable model, disregarding cost")
    bias_group.add_argument("--reliability", action="store_true", help="Routing Bias: Prioritize models with highest uptime SLA")
    
    parser.add_argument(
        "--tui-enhanced",
        action="store_true",
        help="Launch the next-gen Textual UI instead of the standard interactive CLI.",
    )

    args = parser.parse_args()
    if args.analyzer_strategy and not args.router_enabled:
        parser.error("--analyzer-strategy requires --router-enabled")
    if args.intelligent_analyzer and args.analyzer_strategy not in {None, "existing_llm"}:
        parser.error("--intelligent-analyzer conflicts with the selected --analyzer-strategy")
    
    # Determine routing bias
    routing_bias = None
    if args.fast: routing_bias = "fast"
    elif args.cost: routing_bias = "cost"
    elif args.intelligence: routing_bias = "intelligence"
    elif args.reliability: routing_bias = "reliability"

    # Resolve RBAC permissions
    from rbac import resolve_permissions, get_admin_resource_set, log_audit_resolution, verify_password
    from rbac.models import current_authz
    if args.multi_user:
        import getpass
        username_input = input("WorkerXY Login Username: ").strip() or "viewer"
        password_input = getpass.getpass("Password: ")
        if not verify_password(username_input, password_input):
            print("Authentication failed. Access denied.")
            sys.exit(1)
        authz = resolve_permissions(username_input)
        log_audit_resolution(authz)
    else:
        authz = get_admin_resource_set(username=os.environ.get("WORKERXY_USER", os.getlogin()))

    current_authz.set(authz)

    # Set log levels immediately
    from net_deepagent_cli.communication.logger import set_log_level, set_screen_log_level
    set_log_level(args.log_level)
    # Screen level: --monitor if provided, else fall back to --log-level
    screen_level = args.monitor if args.monitor is not None else args.log_level
    set_screen_log_level(screen_level)

    # Enable monitorability if requested via flag
    if args.monitorability:
        try:
            from monitorability.monitorability_config import set_monitorability_enabled
            set_monitorability_enabled(True)
        except ImportError:
            pass
    
    # Load or create config
    config_manager = AgentConfig(args.agent)
    config_manager.save_config(args)
    config = config_manager.load_config()
    
    # Override config with CLI args if provided
    # (Simplified for now, just use args)
    
    ui = TerminalUI(args.agent)
    ui.print_message(f"Starting CoworkerX Networking CLI (User: {authz.username}, Roles: {authz.roles})...", role="system")
    
    try:
        # Step 1: Create the agent
        if args.router_enabled:
            ui.print_message("Initializing agent with Dynamic Model Router enabled. Static model selections will be ignored.", role="system")
        else:
            ui.print_message(f"Initializing agent with model {args.model}...", role="system")
        
        # We'll try to initialize the agent. If it hangs, the user sees the message above.
        agent = await create_cli_agent(
            agent_name=args.agent,
            mcp_server_urls=args.mcp_server_url,
            main_model_name=args.model,
            subagent_model_name=args.subagent_model,
            design_model_name=args.design_model,
            auto_approve=args.auto_approve,
            ui=ui,
            extra_tools=[],
            use_hashicorp=args.hashicorp,
            llm_proxy_base_url=args.llm_proxy_base_url,
            llm_proxy_ssl_verify=False if args.llm_proxy_no_verify else None,
            router_enabled=args.router_enabled,
            routing_bias=routing_bias,
            intelligent_analyzer=args.intelligent_analyzer,
            analyzer_model=args.analyzer_model,
            analyzer_strategy=args.analyzer_strategy,
            decisions_options={
                "timeout_ms": args.decisions_timeout_ms,
                "confidence_threshold": args.decisions_confidence_threshold,
                "input_character_limit": args.decisions_input_character_limit,
                "fallback_strategy": args.decisions_fallback_strategy,
            } if args.analyzer_strategy == "openai_decisions" else None,
            intelligent_evaluator=args.intelligent_evaluator,
            evaluator_model=args.evaluator_model,
            authz=authz
        )
        
        ui.print_message("Agent initialized successfully.", role="system")

        # Step 2: Run interactive loop OR next-gen TUI
        if getattr(args, "tui_enhanced", False):
            # Launch Textual TUI — agent feeds events through the shared EventBus
            from net_deepagent_cli.tui.app import WorkerXYApp
            from services.event_bus import get_event_bus
            from net_deepagent_cli.tui.events.event_types import UserMessageReceived
            from net_deepagent_cli.tui.services.ui_state import get_ui_state

            # Pre-populate conversation with system status
            bus = get_event_bus()

            # Initialize Automata Manager for background task scheduling
            from net_deepagent_cli.automata import AutomataManager
            from tools_helpers.automata_tools import set_automata_manager
            
            automata_manager = AutomataManager(ui.agent_name, agent)
            automata_manager.start()
            set_automata_manager(automata_manager)

            tui_app = WorkerXYApp(agent=agent, automata_manager=automata_manager)
            await tui_app.run_async(mouse=False)
        else:
            # Standard interactive loop (unchanged)
            await interactive_loop(agent, args, ui)
        
    except Exception as e:
        ui.print_message(f"Failed to start agent: {str(e)}", role="error")
        import traceback
        from rich.markup import escape
        ui.console.print(f"[dim]{escape(traceback.format_exc())}[/dim]")
        sys.exit(1)
    finally:
        # Cleanup resources
        if 'agent' in locals() and hasattr(agent, 'cleanup'):
            ui.print_message("Cleaning up resources...", role="system")
            await agent.cleanup()

def main():
    """Synchronous entry point"""
    try:
        asyncio.run(run_cli())
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
