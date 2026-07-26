"""
WorkerXY Admin Panel (Phase 2 Multi-User & RBAC Management)
===========================================================
Streamlit page accessible exclusively to users with the `admin` role.
Provides user management, role capability viewing/editing, and global session auditing.
"""

from pathlib import Path
import json
import streamlit as st
import pandas as pd

# RBAC imports
from rbac.repository import JSONRBACRepository
from rbac.schemas import UserConfigModel, RoleConfigModel
from utils.session_persistence import SessionPersistence

st.set_page_config(page_title="WorkerXY — Admin Panel", page_icon="🔐", layout="wide")

# Access Control Check
active_authz = st.session_state.get("authz")
if not active_authz or not active_authz.is_admin:
    st.error("⛔ 403 Forbidden: Administrator access required.")
    st.caption("You do not have permission to view or manage system RBAC settings.")
    st.stop()

st.title("🔐 WorkerXY Administration Panel")
st.caption(f"Authenticated as Admin: `{active_authz.username}`")
st.markdown("---")

repo = JSONRBACRepository()

tab_users, tab_roles, tab_sessions = st.tabs([
    "👥 User Management", "🛡️ Role Management", "💾 Active Sessions Audit"
])

# ── Tab 1: User Management ──────────────────────────────────────────────────
with tab_users:
    st.subheader("👥 User Management (`users.json`)")
    st.caption("Manage user accounts, active status, and assigned roles.")

    users = repo.list_users()
    user_rows = [
        {
            "username": u.username,
            "display_name": u.display_name,
            "roles": ", ".join(u.roles),
            "active": u.active,
        }
        for u in users
    ]

    df_users = pd.DataFrame(user_rows)
    
    edited_users_df = st.data_editor(
        df_users,
        num_rows="dynamic",
        use_container_width=True,
        key="users_editor",
        column_config={
            "username": st.column_config.TextColumn("Username", required=True),
            "display_name": st.column_config.TextColumn("Display Name"),
            "roles": st.column_config.TextColumn("Roles (comma-separated)", help="e.g. noc_engineer, lab_admin"),
            "active": st.column_config.CheckboxColumn("Active"),
        }
    )

    if st.button("💾 Save User Changes", type="primary", key="save_users_btn"):
        try:
            new_users = []
            for _, row in edited_users_df.iterrows():
                uname = str(row["username"]).strip()
                if not uname:
                    continue
                roles_list = [r.strip() for r in str(row["roles"]).split(",") if r.strip()]
                new_users.append(
                    UserConfigModel(
                        username=uname,
                        display_name=str(row["display_name"]).strip() or uname,
                        roles=roles_list,
                        active=bool(row["active"]),
                    )
                )
            
            repo.save_users(new_users)
            st.success("✅ User configuration saved successfully!")
            st.rerun()
        except Exception as e:
            st.error(f"Failed to save user changes: {e}")

# ── Tab 2: Role Management ──────────────────────────────────────────────────
with tab_roles:
    st.subheader("🛡️ Role Management (`roles.json`)")
    st.caption("Inspect and edit roles and capability grants.")

    roles = repo.list_roles()
    role_rows = [
        {
            "name": r.name,
            "display_name": r.display_name,
            "description": r.description,
            "capabilities": ", ".join(r.capabilities),
            "device_scopes": ", ".join(r.device_scopes),
        }
        for r in roles
    ]

    df_roles = pd.DataFrame(role_rows)

    edited_roles_df = st.data_editor(
        df_roles,
        num_rows="dynamic",
        use_container_width=True,
        key="roles_editor",
        column_config={
            "name": st.column_config.TextColumn("Role ID", required=True),
            "display_name": st.column_config.TextColumn("Display Name"),
            "description": st.column_config.TextColumn("Description"),
            "capabilities": st.column_config.TextColumn("Capabilities (comma-separated)"),
            "device_scopes": st.column_config.TextColumn("Device Scopes (comma-separated)"),
        }
    )

    if st.button("💾 Save Role Changes", type="primary", key="save_roles_btn"):
        try:
            for _, row in edited_roles_df.iterrows():
                rname = str(row["name"]).strip()
                if not rname:
                    continue
                caps = [c.strip() for c in str(row["capabilities"]).split(",") if c.strip()]
                scopes = [s.strip() for s in str(row["device_scopes"]).split(",") if s.strip()]
                role_model = RoleConfigModel(
                    name=rname,
                    display_name=str(row["display_name"]).strip() or rname,
                    description=str(row["description"]).strip(),
                    capabilities=caps,
                    device_scopes=scopes,
                )
                repo.save_role(role_model)
            st.success("✅ Role configuration saved successfully!")
            st.rerun()
        except Exception as e:
            st.error(f"Failed to save role changes: {e}")

# ── Tab 3: Active Sessions Audit ─────────────────────────────────────────────
with tab_sessions:
    st.subheader("💾 Global Active Sessions Audit")
    st.caption("View all saved sessions across all system users.")

    try:
        sp = SessionPersistence()
        all_sessions = sp.list_sessions(is_admin=True)
        if not all_sessions:
            st.info("No saved sessions found in the system.")
        else:
            sess_rows = [
                {
                    "Owner": s.get("owner", "local_admin"),
                    "Session ID": s.get("session_id"),
                    "Title": s.get("title", "Untitled"),
                    "Messages": s.get("message_count", 0),
                    "Last Modified": s.get("last_activity", "")[:19],
                    "Size (bytes)": s.get("size_bytes", 0),
                }
                for s in all_sessions
            ]
            st.dataframe(pd.DataFrame(sess_rows), use_container_width=True)
    except Exception as e:
        st.warning(f"Error loading session list: {e}")
