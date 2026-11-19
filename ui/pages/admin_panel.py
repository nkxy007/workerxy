"""
WorkerXY Admin Panel (Phase 3 — SQLite-backed RBAC Management)
================================================================
Streamlit page accessible exclusively to users with the `admin` role.
Provides live CRUD for users and roles (backed by SQLiteRBACRepository),
capability checklist via discover_capabilities(), password management,
and global session auditing.
"""

from pathlib import Path
import sys

# This page can be loaded before the main workspace script.
WORKERXY_ROOT = str(Path(__file__).resolve().parents[2])
while WORKERXY_ROOT in sys.path:
    sys.path.remove(WORKERXY_ROOT)
sys.path.insert(0, WORKERXY_ROOT)

import streamlit as st
import pandas as pd

# RBAC imports
from rbac.backend import get_repository
from rbac.schemas import UserConfigModel, RoleConfigModel
from rbac.discovery import discover_capabilities
from rbac.resolver import hash_password
from utils.session_persistence import SessionPersistence

from rbac import load_sso_config, save_sso_config, is_keycloak_reachable

st.set_page_config(page_title="WorkerXY — Admin Panel", page_icon="🔐", layout="wide")

# ── Access Control ────────────────────────────────────────────────────────────
active_authz = st.session_state.get("authz")
if not active_authz or not active_authz.is_admin:
    st.error("⛔ 403 Forbidden: Administrator access required.")
    st.caption("You do not have permission to view or manage system RBAC settings.")
    st.stop()

st.title("🔐 WorkerXY Administration Panel")
st.caption(f"Authenticated as Admin: `{active_authz.username}`")
st.markdown("---")

repo = get_repository()

tab_users, tab_roles, tab_sso, tab_sessions, tab_vpn, tab_vpn_logs = st.tabs([
    "👥 User Management", "🛡️ Role Management", "⚙️ SSO / Keycloak Settings", "💾 Active Sessions Audit",
    "🔐 VPN Setup", "📜 VPN Logs"
])

with tab_vpn:
    from ui.vpn_setup import render_vpn_setup
    render_vpn_setup(active_authz, log_container=tab_vpn_logs)

# ── Tab 1: User Management ───────────────────────────────────────────────────
with tab_users:
    st.subheader("👥 User Management")

    # ── Add User form ──
    with st.expander("➕ Add New User", expanded=False):
        with st.form("add_user_form"):
            new_username = st.text_input("Username")
            new_display = st.text_input("Display Name")
            all_role_names = [r.name for r in repo.list_roles()]
            new_roles = st.multiselect("Roles", options=all_role_names)
            new_password = st.text_input("Initial Password", type="password",
                                         help="Leave blank to allow password-free bootstrap access.")
            new_active = st.checkbox("Active", value=True)
            submitted = st.form_submit_button("Create User")
            if submitted:
                if not new_username.strip():
                    st.error("Username is required.")
                else:
                    phash = hash_password(new_password) if new_password.strip() else None
                    repo.save_user(UserConfigModel(
                        username=new_username.strip(),
                        display_name=new_display.strip() or new_username.strip(),
                        roles=new_roles,
                        active=new_active,
                        password_hash=phash,
                    ))
                    st.success(f"✅ User '{new_username}' created.")
                    st.rerun()

    # ── Existing Users ──
    st.markdown("#### Existing Users")
    users = repo.list_users()
    all_role_names = [r.name for r in repo.list_roles()]

    for user in users:
        with st.expander(f"👤 {user.display_name} (`{user.username}`)", expanded=False):
            col1, col2 = st.columns([3, 1])
            with col1:
                new_display = st.text_input("Display Name", value=user.display_name,
                                            key=f"dn_{user.username}")
                new_roles = st.multiselect("Roles", options=all_role_names,
                                           default=user.roles, key=f"roles_{user.username}")
                new_active = st.checkbox("Active", value=user.active, key=f"active_{user.username}")

                if st.button("💾 Save", key=f"save_{user.username}"):
                    repo.save_user(UserConfigModel(
                        username=user.username,
                        display_name=new_display.strip() or user.username,
                        roles=new_roles,
                        active=new_active,
                        password_hash=user.password_hash,
                    ))
                    st.success(f"✅ User '{user.username}' updated.")
                    st.rerun()

            with col2:
                st.markdown("**SSO / Identity Binding**")
                if getattr(user, "sso_sub", None):
                    st.caption(f"SSO Sub: `{user.sso_sub[:16]}...`")
                    if st.button("🔗 Unlink SSO", key=f"unlink_sso_{user.username}"):
                        user.sso_sub = None
                        repo.save_user(user)
                        st.success("✅ SSO unlinked.")
                        st.rerun()
                else:
                    st.caption("No SSO Subject linked")

                st.markdown("**Password Reset**")
                new_pw = st.text_input("New Password", type="password",
                                       key=f"pw_{user.username}")
                if st.button("🔑 Reset Password", key=f"reset_pw_{user.username}"):
                    if new_pw.strip():
                        repo.save_user(UserConfigModel(
                            username=user.username,
                            display_name=user.display_name,
                            roles=user.roles,
                            active=user.active,
                            password_hash=hash_password(new_pw.strip()),
                            sso_sub=user.sso_sub,
                        ))
                        st.success("✅ Password updated.")
                    else:
                        st.warning("Enter a new password first.")

                st.markdown("---")
                if st.button("🗑️ Delete User", type="secondary", key=f"del_{user.username}"):
                    if user.username == active_authz.username:
                        st.error("Cannot delete your own account.")
                    else:
                        repo.delete_user(user.username)
                        st.success(f"Deleted '{user.username}'.")
                        st.rerun()


# ── Tab 2: Role Management ───────────────────────────────────────────────────
with tab_roles:
    st.subheader("🛡️ Role Management")

    # Discover all available capabilities from the live system
    try:
        all_capabilities = sorted(discover_capabilities())
    except Exception:
        all_capabilities = []

    # ── Add Role form ──
    with st.expander("➕ Create New Role", expanded=False):
        with st.form("add_role_form"):
            new_role_id = st.text_input("Role ID (e.g. datacenter_a_admin)")
            new_role_display = st.text_input("Display Name")
            new_role_desc = st.text_input("Description")
            new_role_caps = st.multiselect("Capabilities", options=all_capabilities)
            new_role_scopes_raw = st.text_input("Device Scopes (comma-separated)",
                                                placeholder="dc-a-*, 10.100.*")
            submitted = st.form_submit_button("Create Role")
            if submitted:
                if not new_role_id.strip():
                    st.error("Role ID is required.")
                else:
                    scopes = [s.strip() for s in new_role_scopes_raw.split(",") if s.strip()]
                    repo.save_role(RoleConfigModel(
                        name=new_role_id.strip(),
                        display_name=new_role_display.strip() or new_role_id.strip(),
                        description=new_role_desc.strip(),
                        capabilities=new_role_caps,
                        device_scopes=scopes,
                    ))
                    st.success(f"✅ Role '{new_role_id}' created.")
                    st.rerun()

    # ── Existing Roles ──
    st.markdown("#### Existing Roles")
    roles = repo.list_roles()

    for role in roles:
        with st.expander(f"🛡️ {role.display_name} (`{role.name}`)", expanded=False):
            new_display = st.text_input("Display Name", value=role.display_name,
                                        key=f"rdisplay_{role.name}")
            new_desc = st.text_input("Description", value=role.description,
                                     key=f"rdesc_{role.name}")

            # Capability checklist — multiselect from discovered capabilities
            current_caps = role.capabilities
            # Include any existing caps not in discovered (custom or dynamic caps)
            all_opts = sorted(set(all_capabilities) | set(current_caps))
            new_caps = st.multiselect(
                "Capabilities",
                options=all_opts,
                default=[c for c in current_caps if c in all_opts],
                key=f"rcaps_{role.name}",
                help="Discovered capabilities from connected MCP servers, subagents, and tools.",
            )
            # Allow adding free-text caps (e.g. wildcard *)
            extra_caps_raw = st.text_input(
                "Additional capabilities (comma-separated, e.g. * or cap_mcp_custom_server)",
                key=f"rextracaps_{role.name}",
                value=", ".join(c for c in current_caps if c not in all_opts),
            )
            extra_caps = [c.strip() for c in extra_caps_raw.split(",") if c.strip()]

            scopes_raw = st.text_input(
                "Device Scopes (comma-separated)",
                value=", ".join(role.device_scopes),
                key=f"rscopes_{role.name}",
            )
            scopes = [s.strip() for s in scopes_raw.split(",") if s.strip()]

            col1, col2 = st.columns([1, 1])
            with col1:
                if st.button("💾 Save Role", key=f"save_role_{role.name}"):
                    final_caps = list(dict.fromkeys(new_caps + extra_caps))  # dedup, order-stable
                    repo.save_role(RoleConfigModel(
                        name=role.name,
                        display_name=new_display.strip() or role.name,
                        description=new_desc.strip(),
                        capabilities=final_caps,
                        device_scopes=scopes,
                    ))
                    st.success(f"✅ Role '{role.name}' updated.")
                    st.rerun()
            with col2:
                if st.button("🗑️ Delete Role", type="secondary", key=f"del_role_{role.name}"):
                    repo.delete_role(role.name)
                    st.success(f"Deleted role '{role.name}'.")
                    st.rerun()


# ── Tab 3: SSO / Keycloak Settings ───────────────────────────────────────────
with tab_sso:
    st.subheader("⚙️ Keycloak Single Sign-On (SSO) Configuration")
    st.caption("Manage authentication parameters saved in `~/.net-deepagent/rbac/sso.json`.")

    sso_cfg = load_sso_config() or {}
    sso_reachable = is_keycloak_reachable(sso_cfg) if sso_cfg else False

    if sso_reachable:
        st.success("🟢 Keycloak Server: Reachable")
    else:
        st.warning("⚠️ Keycloak Server: Unreachable or Disabled")

    with st.form("sso_config_form"):
        sso_enabled = st.checkbox("Enable SSO Authentication", value=sso_cfg.get("enabled", True))
        
        col_url1, col_url2 = st.columns(2)
        with col_url1:
            kc_internal_url = st.text_input(
                "Keycloak Internal Server URL",
                value=sso_cfg.get("keycloak_internal_url", "http://localhost:8090"),
                help="Server-to-server URL used by WorkerXY for OIDC token exchange and discovery."
            )
            realm_name = st.text_input("Keycloak Realm", value=sso_cfg.get("realm", "workerxy"))
            auto_prov = st.checkbox(
                "Auto-provision New SSO Users",
                value=sso_cfg.get("auto_provision", True),
                help="Automatically create local user accounts for new SSO logins."
            )

        with col_url2:
            kc_public_url = st.text_input(
                "Keycloak Public Browser URL",
                value=sso_cfg.get("keycloak_public_url", ""),
                help="Browser-facing URL for user redirection. Leave empty to use Internal URL."
            )
            client_id = st.text_input("Keycloak Client ID", value=sso_cfg.get("client_id", "workerxy-ui"))
            def_role = st.text_input(
                "Default Role on Provision",
                value=sso_cfg.get("default_role_on_provision", "viewer"),
                help="Role assigned when no group mapping matches."
            )

        st.markdown("#### 👥 Group-to-Role Mappings")
        st.caption("Maps Keycloak Group names to WorkerXY Role names (JSON object format).")
        
        mapping_dict = sso_cfg.get("group_role_mapping", {
            "noc_engineers": "noc_engineer",
            "lab_admins": "lab_admin",
            "admins": "admin",
            "cloud_engineers": "cloud_engineer"
        })
        import json as _json
        mapping_json_str = st.text_area(
            "Group Role Mapping (JSON)",
            value=_json.dumps(mapping_dict, indent=2),
            height=150
        )

        submitted_sso = st.form_submit_button("💾 Save SSO Configuration", type="primary")
        if submitted_sso:
            try:
                parsed_mapping = _json.loads(mapping_json_str)
                updated_cfg = {
                    "enabled": sso_enabled,
                    "keycloak_internal_url": kc_internal_url.strip(),
                    "keycloak_public_url": kc_public_url.strip(),
                    "streamlit_public_url": sso_cfg.get("streamlit_public_url", "http://localhost:8501"),
                    "realm": realm_name.strip(),
                    "client_id": client_id.strip(),
                    "auto_provision": auto_prov,
                    "default_role_on_provision": def_role.strip(),
                    "group_role_mapping": parsed_mapping
                }
                if save_sso_config(updated_cfg):
                    st.success("✅ SSO Configuration saved to `~/.net-deepagent/rbac/sso.json`.")
                    st.rerun()
                else:
                    st.error("Failed to write `sso.json` file.")
            except Exception as _err:
                st.error(f"Invalid JSON format in Group Role Mapping: {_err}")


# ── Tab 4: Active Sessions Audit ─────────────────────────────────────────────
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
