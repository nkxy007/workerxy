# WorkerXY Voice Mode

WorkerXY features a real-time, bidirectional voice interface powered by the **Gemini Live API** (`gemini-3.1-flash-live-preview`). It allows users to naturally converse with the system, describe complex automation tasks, and hear the final execution results spoken back to them.

## How It Works

The Voice Mode uses a **Two-Agent Handoff Architecture** to ensure that natural conversation and complex task execution do not interfere with each other.

### 1. The Voice Intake Assistant (Gemini Live)
When you click the microphone, an `AudioWorklet` in the browser captures your voice as raw PCM audio and streams it over WebSockets to `voice_server.py`. The server immediately forwards this stream to the Gemini Live API. 

The Gemini model acts as a "Receptionist" (configured via `ui/voice_intake_prompt.py`). Its rules are simple:
* Listen to the user's request.
* Ask natural clarifying questions if details (like a device hostname or a Jira ticket number) are missing.
* Do **not** execute the task itself.

### 2. The Handoff (`[TASK_READY]`)
Once the Voice Assistant completely understands the network task you want to perform, it generates a special sentinel token: `[TASK_READY] <Task Description>`. 

`voice_server.py` constantly monitors the transcript stream for this token. When detected, the server:
1. Immediately silences the voice assistant.
2. Updates the UI to show the "⚙️ Agent is working" spinner.
3. Dispatches the full `<Task Description>` to the main **Networking DeepAgent** for execution.

### 3. DeepAgent Execution
The main WorkerXY DeepAgent takes over. It has access to all the Model Context Protocol (MCP) tools, meaning it can SSH into routers, browse the web, open ServiceNow tickets, or interact with Mist WiFi and AWS. It operates entirely in the background.

### 4. Results & Voice Readback
When the DeepAgent finishes executing the task, two things happen instantly:
1. **Visual Output**: The DeepAgent's text response and any generated artifacts (like tables or diagrams) are sent to the UI and displayed on your screen.
2. **Audio Readback**: To complete the voice experience, `voice_server.py` quietly sends the DeepAgent's final result back to the active Gemini Live session with a hidden prompt: *"The task is complete. Here is the final response... Please read this summary aloud..."*. Gemini then naturally speaks the results back to you through your speakers!

## Key Technical Details
* **WebSockets & Real-time streaming:** Audio is streamed directly from the browser to Google's servers with ultra-low latency. Transcript chunks are consolidated dynamically in the UI so the text appears smoothly as a single sentence.
* **Duration Limits:** Gemini Live sessions have a built-in time limit (typically 10-15 minutes). If you hit this limit, the system gracefully shifts into an `Offline` state. Simply click the microphone again to open a fresh session.
* **Security:** Accessing the microphone in modern browsers requires a Secure Context. The server must be accessed via `localhost`, `127.0.0.1`, or over HTTPS. If you are accessing the server remotely without HTTPS, you must use an SSH tunnel (e.g., `ssh -L 8765:localhost:8765`).
