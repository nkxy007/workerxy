# How-To: Using the A2A v1.0 Server

The WorkerXY agent can run as a service provider, allowing other agents to interact with it using the standardized **Agent-to-Agent (A2A) v1.0 protocol**.

---

## 🚀 Launching the Server

The A2A server is integrated into the `headless` worker mode. To launch it, use the `--a2a` flag:

```bash
workerxy headless --a2a --a2a-port 5001 --a2a-host 0.0.0.0
```

- `--a2a`: Enables the HTTP+JSON/REST server.
- `--a2a-port`: (Optional) Port to listen on (default: `5001`).
- `--a2a-host`: (Optional) Host interface to bind to (default: `0.0.0.0`).

---

## 🔍 Discovery

When the server is running, other agents can discover its capabilities via the **Agent Card**:

```bash
curl http://localhost:5001/.well-known/agent-card.json
```

This JSON document describes:
- **Name & Description**: Standard agent identifying info.
- **Capabilities**: Support for `streaming`, `pushNotifications`, etc.
- **Skills**: Auto-populated from your agent's `SKILL.md` files and any registered subagents.

---

## 💬 Communication

### 1. Synchronous Message (Blocking)
Wait for the agent to finish thinking and receive the final Antwort:

```bash
curl -X POST http://localhost:5001/message:send \
  -H "Content-Type: application/a2a+json" \
  -d '{
    "message": {
      "role": "ROLE_USER",
      "parts": [{"text": "Show me the current routing table."}]
    }
  }'
```

### 2. Asynchronous Message (Non-Blocking)
Submit a task and receive a `task_id` immediately. The agent processes it in the background.

```bash
curl -X POST http://localhost:5001/message:send \
  -H "Content-Type: application/a2a+json" \
  -d '{
    "message": {
      "role": "ROLE_USER",
      "parts": [{"text": "Run a full network audit."}]
    },
    "configuration": {
      "returnImmediately": true
    }
  }'
```

You can then poll for the result:
```bash
curl http://localhost:5001/tasks/{task_id}
```

### 3. Streaming (SSE)
Receive real-time token streaming and tool updates:

```bash
curl -X POST http://localhost:5001/message:stream \
  -H "Content-Type: application/a2a+json" \
  -d '{
    "message": {
      "role": "ROLE_USER",
      "parts": [{"text": "Analyze the log files."}]
    }
  }'
```

---

## 🔔 Push Notifications (Webhooks)

You can register a webhook to receive updates when a task state changes (e.g., from `WORKING` to `COMPLETED`).

### During message submission:
```bash
curl -X POST http://localhost:5001/message:send \
  -d '{
    "message": {...},
    "configuration": {
      "pushNotificationConfig": {
        "url": "https://your-webhook-endpoint.com/callback",
        "token": "your-auth-token"
      }
    }
  }'
```

### Or for an existing task:
```bash
curl -X POST http://localhost:5001/tasks/{task_id}/pushNotificationConfigs \
  -d '{"url": "https://example.com/webhook"}'
```

---

## 💾 Persistence

All A2A tasks, message history, and artifacts are persisted to an SQLite database at:
`~/.net-deepagent/db/a2a_tasks.db`

This ensures that even if the headless worker is restarted, clients can still retrieve the status and results of their completed tasks.

---

## 🛠 Integration with Other WorkerXY Agents

To allow another WorkerXY agent to talk to this server, add it to their `/agents` registry:

```bash
# In the CLI of another agent:
/agents add remote-net-agent http://<ip-of-server>:5001
```

Once added, the agent will have a new tool like `communicate_with_remote_net_agent` available to it.
