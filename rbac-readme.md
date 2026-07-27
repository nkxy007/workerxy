# WorkerXY Role-Based Access Control (RBAC) & SSO Documentation

This document describes the design, configuration, and operation of the RBAC and Keycloak Single Sign-On (SSO) system in WorkerXY.

---

## 1. Overview & Architecture

WorkerXY uses a two-tiered security model:
1. **Authentication (Identity)**:
   - **Local Accounts**: Managed via SQLite database using secure `bcrypt` password hashing.
   - **Single Sign-On (SSO)**: OIDC integration with Keycloak (Authorization Code Flow).
2. **Authorization (RBAC & Tool Filtering)**:
   - **Startup Gate**: Filters tools at LLM binding time (`create_network_agent`), removing unauthorized tool definitions from the LLM prompt (primary defense against prompt injection).
   - **Runtime Gate**: `SensitiveToolWrapper` & `SecurityManager` enforce approval policies at execution time.
   - **Data Scoping**: Session history, IT tasks, and memory are strictly isolated per user (`username`).

---

## 2. Storage & Backends

The RBAC storage layer resides in `~/.net-deepagent/rbac/`:
- **SQLite Database (`rbac.db`)**: Primary storage for users, roles, capabilities, device scopes, and Keycloak subject IDs (`sso_sub`).
- **Auto-Migration**: Automatic idempotent migration from legacy `roles.json`/`users.json` to SQLite on boot, backing up original JSON files with `.bk` extensions.

---

## 3. How to Launch WorkerXY with RBAC

### Single-User Mode (Default)
Runs with full administrator privileges (`admin` role):
```bash
python -m ui.app
# OR
workerxy start-ui
```

### Multi-User Local Authentication
Enforces the Multi-User login screen (Username + Password):
```bash
# Via environment variable
 WORKERXY_MULTI_USER=1 streamlit run ui/app.py

# OR via CLI flag
workerxy start-ui --multi-user
workerxy start-cli --multi-user
```

---

## 4. Setting Up Keycloak SSO

### 4.1 Launch Keycloak Container

Start Keycloak using Docker Compose:
```bash
cd /home/toffe/workspace/workerxy
docker compose -f docker-compose-sso.yml up -d
```
Keycloak listens on port `8090` by default (`http://localhost:8090`).

### 4.2 Keycloak Realm & Client Configuration

1. **Realm**: Create a realm named `workerxy`.
2. **Client**: Create an OIDC Client named `workerxy-ui`:
   - **Client Protocol**: OpenID Connect
   - **Access Type / Authentication**: Public Client (No client secret required)
   - **Standard Flow Enabled**: `ON`
   - **Valid Redirect URIs**: `http://localhost:8501/*` (or `http://<SERVER_IP>:8501/*` for LAN/NAT access)
   - **Web Origins**: `+` or `http://<SERVER_IP>:8501`
3. **Groups Mapper**:
   - In `workerxy-ui` Client -> **Client Scopes** -> **Dedicated Scope** -> **Add Mapper** -> **Group Membership**.
   - Set **Name**: `groups`, **Token Claim Name**: `groups`, **Full group path**: `OFF`.
4. **Groups**: Create groups matching WorkerXY role names (e.g. `noc_engineer`, `lab_admin`, `admin`, `viewer`).
5. **Users**: Create test users and assign them to groups.

---

## 5. Remote / LAN / NAT Access Configuration

When accessing WorkerXY and Keycloak from a remote machine across a LAN or behind NAT, set these environment variables on the host before launching Streamlit:

```bash
# Replace 192.168.1.100 with your server's LAN IP or hostname
export WORKERXY_HOST=192.168.1.100

# Streamlit public URL (used as redirect_uri)
export WORKERXY_PUBLIC_URL=http://${WORKERXY_HOST}:8501

# Keycloak public URL (browser login URL)
export KC_PUBLIC_URL=http://${WORKERXY_HOST}:8090

# Keycloak internal URL (server-to-server token exchange)
export KC_INTERNAL_URL=http://localhost:8090

# Enable Multi-User mode & start UI
export WORKERXY_MULTI_USER=1
 WORKERXY_MULTI_USER=1 streamlit run ui/app.py
```

---

## 6. SSO Configuration File (`~/.net-deepagent/rbac/sso.json`)

On initial run, WorkerXY seeds default SSO settings in `~/.net-deepagent/rbac/sso.json`:

```json
{
  "enabled": true,
  "keycloak_internal_url": "http://localhost:8090",
  "keycloak_public_url": "http://localhost:8090",
  "streamlit_public_url": "http://localhost:8501",
  "realm": "workerxy",
  "client_id": "workerxy-ui",
  "auto_provision": true,
  "default_role_on_provision": "viewer",
  "group_role_mapping": {
    "noc_engineers": "noc_engineer",
    "lab_admins": "lab_admin",
    "admins": "admin",
    "cloud_engineers": "cloud_engineer"
  }
}
```

*Note: Environment variables (`WORKERXY_PUBLIC_URL`, `KC_PUBLIC_URL`, `KC_INTERNAL_URL`) override values in `sso.json` at runtime.*

---

## 7. User Provisioning & Account Binding Flow

1. **First-time SSO Login**:
   - WorkerXY extracts `sub` (UUID) and `preferred_username` from the Keycloak ID token.
   - Keycloak groups (e.g. `/noc_engineer`) are normalized and mapped to WorkerXY roles.
   - If a local user with `sso_sub` or `username` exists, account binding takes place.
   - If `auto_provision: true`, a new local SQLite account is automatically created.

2. **Logging Out & Re-Authentication**:
   - The **🚪 Log Out** button in the sidebar clears session storage and triggers Keycloak `prompt=login` forced re-entry upon next SSO click.

3. **Admin Panel**:
   - Admins can manage roles, create local accounts, inspect `sso_sub` bindings, or click **🔗 Unlink SSO** in the UI Admin Panel (`ui/pages/admin_panel.py`).
