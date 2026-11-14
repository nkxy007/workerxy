import asyncio
import sys
import argparse
import logging
import aio_pika
from pathlib import Path

# Add project root to path
sys.path.append(str(Path(__file__).parent.parent))

import creds
from net_deepagent_cli.agent import create_cli_agent
from net_deepagent_cli.communication.listener import run_agent_listener
from net_deepagent_cli.communication.rabbitmq import connection_url
from net_deepagent_cli.ui import TerminalUI
from warnings import filterwarnings
filterwarnings("ignore", category=DeprecationWarning)
filterwarnings("ignore", category=RuntimeWarning)
# ignore typing.NotRequired
filterwarnings("ignore", category=FutureWarning)
filterwarnings("ignore", category=UserWarning)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("net_deepagent_headless")

async def run_headless():
    parser = argparse.ArgumentParser(description="Net DeepAgent Headless - Process jobs from RabbitMQ")
    
    parser.add_argument("--agent", default="net-agent", help="Agent name")
    parser.add_argument("--model", default="gpt-5.6-terra-medium", help="Main model to use")
    parser.add_argument("--subagent-model", default="gpt-5.6-luna-low", help="Subagent model to use")
    parser.add_argument("--design-model", default="gpt-5.1", help="Design model to use")
    parser.add_argument("--mcp-server-url", default=None, help="Optional runtime-injected MCP server URL")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], help="Set the logging level")
    parser.add_argument("--hashicorp", action="store_true", help="Use HashiCorp Vault for credentials")
    parser.add_argument("--monitorability", action="store_true", help="Enable monitorability tracking (accuracy & efficiency recording)")
    
    # A2A Server flags
    parser.add_argument("--a2a", action="store_true", help="Enable A2A v1.0 server alongside RabbitMQ listener")
    parser.add_argument("--a2a-port", type=int, default=5001, help="Port for A2A server (default: 5001)")
    parser.add_argument("--a2a-host", default="0.0.0.0", help="Bind address for A2A server (default: 0.0.0.0)")
    
    args = parser.parse_args()

    # Set log level immediately
    from net_deepagent_cli.communication.logger import set_log_level
    set_log_level(args.log_level)

    # Enable monitorability if requested
    if args.monitorability:
        try:
            from monitorability.monitorability_config import set_monitorability_enabled
            set_monitorability_enabled(True)
            logger.info("Monitorability explicitly enabled via --monitorability flag.")
        except ImportError:
            logger.warning("Monitorability module not found.")
    
    # We still create a TerminalUI instance but it will be largely suppressed
    # or used for formatted logging if needed.
    from net_deepagent_cli.communication.logger import comm_logger
    ui = TerminalUI(args.agent, logger=comm_logger)
    
    logger.info(f"Initializing headless agent '{args.agent}'... with args: {args}")
    
    # RabbitMQ URL from creds
    rabbitmq_url = connection_url()
    
    try:
        # Step 1: Create the agent
        # We pass None for UI to agent creation if we want truly headless, 
        # but create_cli_agent expects some UI for security callbacks if auto_approve is False.
        # For now, we'll pass our UI and assume jobs are auto-approved in headless mode 
        # unless user specifies otherwise.
        from net_deepagent_cli.communication.tools import send_chat_message
        
        agent = await create_cli_agent(
            agent_name=args.agent,
            mcp_server_urls=args.mcp_server_url,
            main_model_name=args.model,
            subagent_model_name=args.subagent_model,
            design_model_name=args.design_model,
            auto_approve=True, # Headless mode usually implies auto-approve or remote approval
            ui=ui,
            extra_tools=[send_chat_message],
            use_hashicorp=args.hashicorp
        )
        
        # Concurrent tasks to run
        background_tasks = []
        
        # Step 2a (optional): Launch A2A v1.0 server
        if args.a2a:
            import uvicorn
            from a2a_capability.a2a_server import create_a2a_v1_app
            
            logger.info(f"🌐 Launching A2A v1.0 server on {args.a2a_host}:{args.a2a_port}...")
            a2a_app = create_a2a_v1_app(
                wrapped_agent=agent,
                agent_name=f"{args.agent} (A2A)",
                host=args.a2a_host,
                port=args.a2a_port,
            )
            
            # Run uvicorn as an asyncio task (non-blocking)
            uvicorn_config = uvicorn.Config(
                a2a_app,
                host=args.a2a_host,
                port=args.a2a_port,
                log_level=args.log_level.lower(),
                access_log=False,
            )
            uvicorn_server = uvicorn.Server(uvicorn_config)
            background_tasks.append(asyncio.create_task(uvicorn_server.serve()))
            logger.info(f"✅ A2A v1.0 server started — Agent Card at http://{args.a2a_host}:{args.a2a_port}/.well-known/agent-card.json")
        
        # Step 2b: Connect to RabbitMQ
        logger.info(f"Connecting to RabbitMQ at {rabbitmq_url}...")
        connection = await aio_pika.connect_robust(rabbitmq_url)
        
        # Step 3: Start listener (and A2A server if enabled) concurrently
        async with connection:
            logger.info("Agent starting listener loop...")
            listener_task = asyncio.create_task(
                run_agent_listener(agent, connection, ui=ui)
            )
            background_tasks.append(listener_task)
            
            # Wait for all tasks — first one to finish/fail triggers shutdown
            done, pending = await asyncio.wait(
                background_tasks,
                return_when=asyncio.FIRST_EXCEPTION,
            )
            
            # If any task raised an exception, propagate it
            for task in done:
                if task.exception():
                    raise task.exception()
            
            # Cancel remaining tasks on clean shutdown
            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            
    except Exception as e:
        logger.error(f"Failed to run headless agent: {e}", exc_info=True)
        sys.exit(1)

if __name__ == "__main__":
    try:
        asyncio.run(run_headless())
    except KeyboardInterrupt:
        logger.info("Headless agent stopped by user.")
