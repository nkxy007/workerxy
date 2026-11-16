from net_deepagent_cli.communication.logger import setup_logger
from net_deepagent_cli.communication.logger import setup_logger, set_process_log_file
from typing import List, Dict, Any
from net_deepagent_cli.ui import TerminalUI
from net_deepagent_cli.commands import handle_command
from net_deepagent_cli.automata import AutomataManager, handle_automata_ui
from net_deepagent_cli.drift import TopicDriftDetector
from net_deepagent_cli.association import InteractionAssociationEngine
import json
import datetime
from pathlib import Path
from langchain_core.messages import message_to_dict, HumanMessage, AIMessage, ToolMessage
from net_deepagent_cli.communication.session import save_session, load_session
from utils.session_archiver import fire_and_forget_archive

# Set unified log file for the entire process
set_process_log_file("main.log")

# Configure logging for net_deepagent_cli
logger = setup_logger("net_deepagent_cli")

async def interactive_loop(agent, args, ui: TerminalUI):
    """Main interactive loop"""
    logger.info(f"Starting interactive session for agent: {ui.agent_name}")
    ui.print_banner()
    
    # Start background tasks
    # Initialize Automata Manager
    # We assume 'agent_name' is available in ui or args?
    # ui.agent_name is available.
    automata_manager = AutomataManager(ui.agent_name, agent)
    automata_manager.start()
    
    # Wire the live manager into automata_tools so the main agent's @tool functions
    # can create / manage jobs programmatically (in addition to the /automata CLI).
    from tools_helpers.automata_tools import set_automata_manager
    set_automata_manager(automata_manager)
    
    # Session state - store as LangChain messages
    messages: List[Any] = []
    
    # Initialize Drift Detector if flag is set
    if getattr(args, 'automatic_context_detection', False):
        drift_detector = TopicDriftDetector(
            model_name=getattr(args, 'drift_model', None),
            embedding_model_name=getattr(args, 'embedding_model', None),
            proxy_base_url=getattr(args, 'llm_proxy_base_url', None),
            proxy_ssl_verify=not getattr(args, 'llm_proxy_no_verify', False)
        )
    else:
        drift_detector = None
    
    # Initialize Association Engine (Lookback)
    lookback_window = getattr(args, 'association_window', 5)
    association_engine = InteractionAssociationEngine(ui.agent_name, lookback_days=lookback_window)
    # Build cache in background-ish way but we want it ready
    await association_engine.build_initial_cache()
    
    if hasattr(agent, 'base_agent'):
        agent.drift_detector = drift_detector
        agent.association_engine = association_engine
    else:
        # In case it's not wrapped for some reason
        agent.drift_detector = drift_detector
        agent.association_engine = association_engine
    
    try:
        while True:
            # Get user input
            user_input = await ui.get_user_input()
            
            if user_input is None:
                # Ctrl+C or EOF
                ui.console.print("\n[yellow]Goodbye![/yellow]")
                break
            
            if not user_input:
                continue
                
            # Handle special commands
            if user_input.startswith("/"):
                if user_input.strip() == "/automata":
                    await handle_automata_ui(ui, automata_manager)
                    continue
                elif user_input.startswith("/automata "):
                     from net_deepagent_cli.automata import process_automata_command
                     arg_str = user_input[len("/automata "):].strip()
                     if arg_str:
                         await process_automata_command(automata_manager, arg_str, ui)
                         continue

                try:
                    await handle_command(user_input, ui, messages, agent=agent)
                except EOFError:
                    break
                continue
            # 1. Check for Past Reference (Association Researcher)
            context_to_inject = None
            if getattr(args, 'automatic_context_detection', False) and association_engine:
                ref_info = await association_engine.detect_reference(user_input, agent)
                if ref_info.get("is_past_reference"):
                    match = ref_info.get("match")
                    context_to_inject = ref_info.get("context_summary")
                    
                    if match and match.get("is_strong_match"):
                        if await ui.prompt_resume_session(match["name"], match["time_hint"]):
                            await handle_command(f"/session resume {match['name']}", ui, messages, agent=agent)
                            continue # Skip current turn as we resumed
                    else:
                        # Clarification logic - Wait for input
                        best_info = f" (Closest match: [bold]{match['name']}[/bold] score {match['score']:.2f})" if match else ""
                        ui.print_message(
                            f"I detected a reference to a past discussion, but I couldn't find a strong matching session.{best_info} "
                            "Could you specify more details or press Enter to skip search?",
                            role="assistant"
                        )
                        
                        # BLOCKING WAIT for details
                        details = await ui.get_user_input()
                        if details:
                            # Try one more time with added details
                            new_query = f"{user_input} - {details}"
                            ref_info = await association_engine.detect_reference(new_query, agent)
                            match = ref_info.get("match")
                            context_to_inject = ref_info.get("context_summary")
                            
                            if match and match.get("is_strong_match"):
                                if await ui.prompt_resume_session(match["name"], match["time_hint"]):
                                    await handle_command(f"/session resume {match['name']}", ui, messages, agent=agent)
                                    continue
                            elif match:
                                ui.print_message(f"Still no perfect match (Best: {match['name']} @ {match['score']:.2f}). Proceeding with current session.", role="system")
                        # If no details or still no match, we just fall through to the normal agent call
            
            # 2. Check for Topic Drift
            if drift_detector and messages:
                print("⚙ Understanding the task connection to current context .....")
                drift_info = await drift_detector.check_drift(messages, user_input)
                # Log detailed info as requested
                logger.info(f"Topic Drift Check: Similarity={drift_info['similarity']:.2f}, "
                            f"Current Topic='{drift_info['current_topic']}', "
                            f"New Input='{drift_info['new_topic']}'")
                
                if drift_info["drift"]:
                    if await ui.prompt_new_session_drift():
                        await handle_command("/session new", ui, messages, agent=agent)
            
            # Add context if researcher found some technical facts
            if context_to_inject:
                from langchain_core.messages import SystemMessage
                injection = f"[SYSTEM RECALL]: Relevant facts from past sessions:\n{context_to_inject}\nUse this to answer the user's question about past topics."
                messages.append(SystemMessage(content=injection))
                logger.info("Context summary injected into main conversation.")

            messages.append(HumanMessage(content=user_input))
            
            # Establish session_id for CLI interactive loop if not already set
            cli_session_id = getattr(ui, "current_session_id", None)
            if not cli_session_id:
                cli_session_id = f"cli_{ui.agent_name}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
                ui.current_session_id = cli_session_id

            # Stream agent response
            await stream_agent_response(
                agent,
                messages,
                ui,
                args.auto_approve,
                task_input=user_input,
                session_id=cli_session_id,
                llm_model=getattr(args, "model", "gpt-5.6-terra-medium"),
            )
            
            # Check for skill updates (if middleware is attached)
            if hasattr(agent, 'skill_learning_middleware'):
                from net_deepagent_cli.automata_skills_ui import handle_skill_updates
                await handle_skill_updates(agent.skill_learning_middleware, ui)
                
    except Exception as e:
        from rich.markup import escape
        ui.console.print(f"[red]Error in interactive loop: {escape(str(e))}[/red]")
    finally:
        if 'automata_manager' in locals():
            automata_manager.stop()

async def stream_agent_response(agent, messages, ui: TerminalUI, auto_approve: bool, **kwargs):
    """Stream agent response with real-time updates"""
    import time
    start_time = time.time()
    
    # In LangGraph/DeepAgent, the state is passed. 
    try:
        chat_channel_id = kwargs.get("chat_channel_id") or kwargs.get("discord_channel_id")
        author = kwargs.get("author")
        session_id = kwargs.get("session_id") or getattr(ui, "current_session_id", None) or f"cli_{ui.agent_name}"
        trace_id = f"task-{int(start_time * 1000)}"
        turn_prompt_tokens = 0
        turn_completion_tokens = 0
        turn_cost = 0.0

        from services.trace_db import get_trace_db
        from utils.model_registry import calculate_cost
        from utils.session_persistence import record_token_usage
        trace_db = get_trace_db()
        await trace_db.save_trace(
            trace_id=trace_id,
            session_id=session_id,
            task_input=kwargs.get("task_input", ""),
            source="deep_agent",
            status="running",
            start_time=start_time,
        )
        
        # We use a Live display for the assistant's growing message
        with ui.show_progress("Agent is thinking...") as progress:
            task = progress.add_task("Processing request...", total=100)
            
            # Since we're using deepagents which wraps a langgraph, 
            # we'll use astream with the messages
            
            last_message_count = len(messages)
            last_message_content_length = 0
            
            # Build the full input state including any extra metadata (like chat_channel_id)
            input_state = {"messages": messages}
            input_state.update(kwargs)
            
            from monitorability.callbacks import MonitorabilityToolTracker
            from utils.model_router import (
                persist_router_audit_spans,
                start_router_model_tracking,
                stop_router_model_tracking,
            )
            tool_tracker = MonitorabilityToolTracker()
            _tracking_token = start_router_model_tracking(kwargs.get("task_input") or None)
            
            async for chunk in agent.astream(
                input_state,
                config={"callbacks": [tool_tracker]},
                stream_mode="values" # This gives the full state at each step
            ):
                if "messages" in chunk:
                    all_messages = chunk["messages"]
                    
                    # Handle mutations on the very last message (e.g. from ToolMonitorMiddleware)
                    if len(all_messages) > 0 and len(all_messages) == last_message_count:
                        last_msg = all_messages[-1]
                        if isinstance(last_msg, AIMessage) and last_msg.content:
                            current_len = len(last_msg.content)
                            if current_len > last_message_content_length:
                                # The message content grew (was mutated)
                                if isinstance(last_msg.content, str):
                                    new_text = last_msg.content[last_message_content_length:]
                                    ui.print_message(new_text, role="assistant")
                                elif isinstance(last_msg.content, list):
                                    new_items = last_msg.content[last_message_content_length:]
                                    for item in new_items:
                                        if isinstance(item, dict) and item.get("type") == "text":
                                            ui.print_message(item.get("text", ""), role="assistant")
                                last_message_content_length = current_len
                    
                    # If there are new messages, we process them
                    if len(all_messages) > last_message_count:
                        new_msgs = all_messages[last_message_count:]
                        for idx, msg in enumerate(new_msgs):
                            if isinstance(msg, AIMessage):
                                # Update token counts from standardized usage_metadata or legacy response_metadata
                                p_tok = 0
                                c_tok = 0
                                total = 0
                                if hasattr(msg, "usage_metadata") and msg.usage_metadata:
                                    p_tok = msg.usage_metadata.get("input_tokens", 0)
                                    c_tok = msg.usage_metadata.get("output_tokens", 0)
                                    total = msg.usage_metadata.get("total_tokens", p_tok + c_tok)
                                elif hasattr(msg, "response_metadata") and msg.response_metadata:
                                    usage = msg.response_metadata.get("token_usage", {})
                                    p_tok = usage.get("prompt_tokens", 0)
                                    c_tok = usage.get("completion_tokens", 0)
                                    total = usage.get("total_tokens", p_tok + c_tok)
                                
                                if total:
                                    ui.total_tokens += total

                                used_model = getattr(msg, "response_metadata", {}).get("model_name") or kwargs.get("llm_model", "gpt-5.6-terra-medium")
                                if p_tok or c_tok or total:
                                    c_cost = calculate_cost(used_model, p_tok, c_tok)
                                    turn_prompt_tokens += p_tok
                                    turn_completion_tokens += c_tok
                                    turn_cost += c_cost
                                    logger.info(f"📊 [CLI Stream] Token usage: prompt={p_tok}, completion={c_tok}, total={total}, model={used_model}, cost_usd=${c_cost:.6f}")

                                    await trace_db.record_session_tokens(
                                        session_id=session_id,
                                        model=used_model,
                                        agent_name=ui.agent_name,
                                        prompt_tokens=p_tok,
                                        completion_tokens=c_tok,
                                        cost_usd=c_cost,
                                    )
                                    record_token_usage(
                                        session_id=session_id,
                                        model=used_model,
                                        prompt_tokens=p_tok,
                                        completion_tokens=c_tok,
                                        cost_usd=c_cost,
                                        agent_name=ui.agent_name,
                                    )

                                if msg.content:
                                    # If it's a string or list, print it safely
                                    if isinstance(msg.content, str):
                                        ui.print_message(msg.content, role="assistant")
                                    elif isinstance(msg.content, list):
                                        for item in msg.content:
                                            if isinstance(item, dict) and item.get("type") == "text":
                                                ui.print_message(item.get("text", ""), role="assistant")
                                                
                                    # Track content length for mutation detection (only for the very last message in the stream)
                                    if idx == len(new_msgs) - 1:
                                        last_message_content_length = len(msg.content)
                                
                                if hasattr(msg, "tool_calls") and msg.tool_calls:
                                    for tool_call in msg.tool_calls:
                                        # Update progress based on tool
                                        tool_name = tool_call["name"]
                                        if tool_name.startswith("communicate_with_"):
                                            # Derive agent name (e.g., communicate_with_dns_deepagent -> dns-deepagent)
                                            agent_name = tool_name.replace("communicate_with_", "").replace("_", "-")
                                            progress.update(task, description=f"[bold cyan]Waiting for {agent_name}...[/bold cyan]")
                                        else:
                                            progress.update(task, description=f"[bold yellow]Executing {tool_name}...[/bold yellow]")
                                            
                                        ui.print_tool_call(tool_name, tool_call["args"])
                                        
                                        # Human-in-the-loop approval
                                        if not auto_approve and requires_approval(tool_call["name"]):
                                            approval = await ui.request_approval(
                                                tool_call["name"], 
                                                str(tool_call["args"])
                                            )
                                            if approval == "reject":
                                                # How to handle rejection in LangGraph?
                                                # One way is to inject a "user rejected" message or error.
                                                # For now, we'll just log it. In a real implementation, 
                                                # we'd need to stop the execution or send a ToolMessage with failure.
                                                ui.print_message(f"Tool {tool_call['name']} was rejected by user.", role="system")
                                            elif approval == "edit":
                                                ui.print_message("Editing tool calls not yet implemented in this MVP.", role="system")
                            
                            elif isinstance(msg, ToolMessage):
                                # Tool has returned, update progress
                                progress.update(task, description="[bold green]Processing tool output...[/bold green]")
                                pass
                            
                            elif isinstance(msg, AIMessage) and msg.content:
                                # Final response is being generated
                                progress.update(task, description="[bold blue]Finalizing response...[/bold blue]")
                                if isinstance(msg.content, str):
                                    ui.print_message(msg.content, role="assistant")
                                
                        last_message_count = len(all_messages)
                        # Update the messages history for the loop
                        messages.clear()
                        messages.extend(all_messages)
                        
                        # Pass new messages to skill learning middleware
                        if hasattr(agent, 'skill_learning_middleware'):
                            for msg in new_msgs:
                                # Convert LangChain message to simple dict for processing
                                content = ui.normalize_content(msg.content) if msg.content else ""
                                if isinstance(msg, AIMessage):
                                    role = "assistant"
                                elif isinstance(msg, ToolMessage):
                                    role = "tool"
                                    # For tool messages, we might want to include tool name if available
                                    # But process_message handles raw text anyway
                                else:
                                    role = "user"
                                
                                agent.skill_learning_middleware.process_message({'role': role, 'content': content})

        # Save root span and finalize trace in TraceDB
        final_ai = next(
            (
                m for m in reversed(messages)
                if isinstance(m, AIMessage) and not getattr(m, "tool_calls", None)
            ),
            None,
        )
        final_out = final_ai.content if final_ai and isinstance(final_ai.content, str) else None
        used_models = stop_router_model_tracking(_tracking_token)
        recorded_model = ", ".join(used_models) if used_models else kwargs.get("llm_model", "gpt-5.6-terra-medium")
        await persist_router_audit_spans(trace_db, trace_id, used_models)

        span_id = f"span_{trace_id}"
        await trace_db.save_span(
            span_id=span_id,
            trace_id=trace_id,
            name=ui.agent_name,
            kind="agent",
            agent_name=ui.agent_name,
            model=recorded_model,
            status="done",
            start_time=start_time,
            input_payload=kwargs.get("task_input", ""),
        )
        await trace_db.finish_span(
            span_id=span_id,
            trace_id=trace_id,
            status="done",
            output_payload=final_out,
            prompt_tokens=turn_prompt_tokens,
            completion_tokens=turn_completion_tokens,
            cost_usd=turn_cost,
            end_time=time.time(),
        )
        await trace_db.finish_trace(
            trace_id=trace_id,
            status="done",
            task_output=final_out,
            end_time=time.time(),
        )
        trace_db.flush()

        # --- Phase 0: Monitorability Flight Recorder ---
        from monitorability.monitorability_config import monitorability_enabled
        if monitorability_enabled():
            try:
                if final_ai and final_ai.content:
                    tool_details = tool_tracker.tool_calls
                    
                    from monitorability.accuracy_recorder import get_recorder
                    flight_recorder = await get_recorder()
                    await flight_recorder.record(
                        session_id=session_id or f"tui-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}",
                        full_response=final_ai.content,
                        tool_names=tool_details,
                        severity="normal",
                        task_input=kwargs.get("task_input", ""),
                        llm_model=recorded_model,
                    )
                    
                    from monitorability.efficiency_recorder import get_efficiency_recorder
                    eff_recorder = await get_efficiency_recorder()
                    duration_sec = time.time() - start_time
                    await eff_recorder.record_event(
                        task_id=f"{session_id or 'tui'}-{int(start_time)}",
                        session_id=session_id or "tui",
                        tool_call_count=len(tool_details),
                        duration_seconds=duration_sec,
                        task_status="success",
                        tool_details=tool_details,
                        task_input=kwargs.get("task_input", ""),
                        llm_model=recorded_model,
                    )
            except Exception as e:
                logger.error(f"Flight/Efficiency recorder failed: {e}", exc_info=True)

        # --- Phase 1: Discord auto-reply (headless mode only) ---
        # Fires once after the full agent turn completes (all tool iterations done).
        # No-op in interactive CLI mode — chat_channel_id is never present there.
        chat_channel_id = kwargs.get("chat_channel_id") or kwargs.get("discord_channel_id")
        author = kwargs.get("author")
        if chat_channel_id:
            final_ai = next(
                (
                    m for m in reversed(messages)
                    if isinstance(m, AIMessage) and not getattr(m, "tool_calls", None)
                ),
                None,
            )
            if final_ai and final_ai.content:
                from net_deepagent_cli.communication.tools import send_final_reply_to_chat
                logger.info("Phase 1: Sending final AI response to Chat channel...")
                await send_final_reply_to_chat(
                    final_ai,
                    channel_id=chat_channel_id,
                    channel_name=kwargs.get("channel_name"),
                )

        # --- Memory Feature: Persistent Session Saving ---
        if session_id:
            try:
                # We load the existing session state to append the NEW messages generated in this turn
                session = load_session(session_id)
                session["messages"] = messages
                save_session(session_id, session)
                logger.info(f"Memory synced for session {session_id}")
                # Archive to ChromaDB asynchronously (fire-and-forget, non-blocking)
                fire_and_forget_archive(messages, session_id)
            except Exception as e:
                logger.error(f"Failed to sync memory for session {session_id}: {e}")
        
        # --- Legacy/Fallback Session Saving (per author per timestamp) ---
        elif author and (chat_channel_id or kwargs.get("channel_name")):
            try:
                # Target directory: ~/.net_deepagent/online_chat_sessions/<user-id>/
                base_dir = Path.home() / ".net_deepagent" / "online_chat_sessions" / str(author)
                base_dir.mkdir(parents=True, exist_ok=True)
                
                # Filename: timestamp.json
                timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                filepath = base_dir / f"{timestamp}.json"
                
                # Serialize and save
                serialized_messages = [message_to_dict(m) for m in messages]
                with open(filepath, 'w') as f:
                    json.dump(serialized_messages, f, indent=2)
                    
                logger.info(f"Online session saved for user {author} to {filepath}")
                # Archive to ChromaDB asynchronously (fire-and-forget, non-blocking)
                fire_and_forget_archive(messages, f"{author}_{timestamp}")
            except Exception as e:
                logger.error(f"Failed to save online session for {author}: {e}")

    except Exception as e:
        ui.print_message(f"An error occurred: {str(e)}", role="error")
        import traceback
        from rich.markup import escape
        ui.console.print(f"[dim]{escape(traceback.format_exc())}[/dim]")

def requires_approval(tool_name: str) -> bool:
    """Check if tool requires human approval"""
    # Sensitive tools that should be approved by default
    sensitive_tools = [
        "Unified_SSH_configuration_tool", 
        "ssh_tool", 
        "write_file", 
        "delete_file", 
        "aws_tool", 
        "azure_tool", 
        "gcp_tool"
    ]
    return tool_name in sensitive_tools
