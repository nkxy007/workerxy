"""Streamlit VPN setup, isolated from agent startup and model credentials."""
import streamlit as st
import time
import re

from utils.vpn_setup import (VpnSetup, VpnSetupError, require_admin, proposal_choices,
                             IDENTITY_TYPES, split_ike_identity, format_ike_identity)


def _stage_summary(lines, status=None, recorded=False):
    text = '\n'.join(lines)
    child_up = status == 'connected' or bool(re.search(
        r'CHILD_SA protected-subnets\{\d+\} established\b', text))
    ike_up = child_up or bool(re.search(r'IKE_SA .* established between ', text))
    failure = status == 'failed'
    suffix = ' (recorded)' if recorded else ''
    ike, ipsec = st.columns(2)
    ike.metric('IKE', 'Established' + suffix if ike_up else
               ('Not established' if failure else 'Not confirmed'))
    ipsec.metric('IPsec / CHILD_SA', 'Established' + suffix if child_up else
                 ('Not established' if failure else 'Not confirmed'))


def _clear_logs():
    for key in ('vpn_attempt', 'vpn_recent_log', 'vpn_log_view'):
        st.session_state.pop(key, None)


def _attempt_result(attempt):
    message = attempt.get('message', 'No final connection result was received.')
    if attempt.get('status') == 'connected':
        st.success(message)
    elif attempt.get('status') in ('timeout', 'output_limit', 'interrupted'):
        st.warning(message)
    else:
        st.error(message)


def _host_route_action(setup, action):
    try:
        result = setup.host_routes(action)
        st.session_state['vpn_host_routes'] = result
        if result.get('ready'):
            st.success('WorkerXY host routes verified through the VPN gateway with a protected bridge source. No additional NAT is used.')
        elif action == 'remove':
            st.info('Removed this setup’s owned host routes; unrelated routes were preserved.')
        else:
            st.warning('Host route is not ready. Inspect the plan/conflicts and install the OS helper before applying.')
    except (VpnSetupError, OSError) as error:
        message = str(error) if isinstance(error, VpnSetupError) else 'Host route operation could not access its state.'
        st.session_state['vpn_host_routes'] = {'ready':False,'error':message}
        st.warning('WorkerXY host routing: ' + message)


def _reconcile_host_routes(setup):
    if setup.load()['VPN_HOST_ROUTING'] == 'true':
        _host_route_action(setup, 'apply')
    elif (setup.directory / 'host-route-owner').exists():
        _host_route_action(setup, 'remove')


def _connect_with_log(setup):
    attempt = {'status': 'running', 'phase': 'Contacting VPN peer', 'lines': [], 'elapsed': 0}
    stages = {'Contacting VPN peer': 10, 'IKE algorithms negotiated': 35,
              'Peer authenticated': 60, 'IKE session established': 80,
              'Protected tunnel established': 100}
    updates = setup.connect_events()
    last_render = 0
    with st.status('VPN negotiation in progress', expanded=True) as status:
        progress = st.progress(10, text=attempt['phase'])
        logs = st.empty()
        try:
            for update in updates:
                old_phase = attempt['phase']
                if update['type'] == 'log':
                    attempt['phase'] = update['phase']
                    attempt['elapsed'] = update['elapsed']
                    if update['line']:
                        attempt['lines'] = [*attempt['lines'], update['line']][-200:]
                else:
                    attempt.update(update)
                now = time.monotonic()
                if update['type'] == 'result' or attempt['phase'] != old_phase or now - last_render >= .2:
                    progress.progress(stages.get(attempt['phase'], 10), text=attempt['phase'])
                    logs.code('\n'.join(attempt['lines']), language='text')
                    st.session_state['vpn_attempt'] = dict(attempt)
                    last_render = now
        except (VpnSetupError, OSError) as error:
            attempt.update(status='failed', message=str(error) if isinstance(error, VpnSetupError)
                           else 'Could not read the negotiation process. Check gateway access.')
        finally:
            updates.close()
            if attempt['status'] == 'running':
                attempt.update(status='interrupted', message='Log collection was interrupted. Check active tunnels before retrying.')
                st.session_state['vpn_attempt'] = dict(attempt)
        if attempt['status'] == 'running':
            attempt.update(status='failed', message='Negotiation observation ended without a final result.')
        connected = attempt['status'] == 'connected'
        if connected:
            progress.progress(100, text='Protected tunnel established')
        status.update(label=('VPN tunnel established — logging stopped' if connected
                             else 'VPN negotiation ended — logging stopped'),
                      state='complete' if connected else 'error', expanded=True)
    st.session_state['vpn_attempt'] = dict(attempt)
    st.caption(f"Last connection attempt: {attempt['elapsed']} seconds. Log collection is stopped.")
    _stage_summary(attempt['lines'], attempt['status'])
    _attempt_result(attempt)
    if attempt['status'] == 'connected' and setup.load()['VPN_HOST_ROUTING'] == 'true':
        _host_route_action(setup, 'apply')


def render_vpn_setup(authz, log_container=None):
    try:
        require_admin(authz)
    except PermissionError:
        st.error('VPN setup requires an administrator.')
        return
    st.subheader('VPN gateway setup')
    st.write('Configure an IKEv2 site-to-site tunnel using a pre-shared key. Settings belong to the Docker host running Streamlit.')
    st.info('Containers sharing the gateway namespace use its IPsec policies directly. For WorkerXY running on this Linux Docker host, enable host routing below to add routes through the gateway without additional NAT.')
    setup = VpnSetup(authz)
    log_area = log_container if log_container is not None else st.container()
    with log_area:
        st.subheader('VPN negotiation logs')
        st.caption('IKE and IPsec results are separate. Live logging stops at the result; recent logs are a read-only snapshot.')
    if st.session_state.pop('vpn_clear_secrets', False):
        for key in ('psk', 'admin_password', 'rabbitmq_password'):
            st.session_state.pop('vpn_' + key, None)
    try:
        values, stored = setup.load(), setup.secret_status()
    except (VpnSetupError, OSError):
        st.error('VPN configuration storage is unavailable.')
        return
    initialized = (setup.directory / '.env.vpn').is_file()
    with log_area:
        if st.button('Read recent gateway logs', key='vpn_read_recent_logs', disabled=not initialized):
            try:
                st.session_state['vpn_recent_log'] = setup.recent_negotiation_logs()
                st.session_state['vpn_log_view'] = 'recent'
            except (VpnSetupError, OSError) as error:
                st.error(str(error) if isinstance(error, VpnSetupError) else 'Could not read gateway logs.')
        if st.button('Clear negotiation log', key='vpn_clear_attempt'):
            _clear_logs()
        log_output = st.container()
    labels = {
        'VPN_REMOTE_ADDRESS': 'Remote gateway address', 'VPN_LOCAL_SUBNET': 'Container subnet / local traffic selector',
        'VPN_REMOTE_SUBNET': 'Remote protected subnet', 'STRONGMAN_BIND_ADDRESS': 'Management bind address',
        'STRONGMAN_PORT': 'Management port', 'STRONGMAN_ADMIN_USERNAME': 'strongMan administrator',
        'RABBITMQ_USER': 'RabbitMQ username',
    }
    with st.form('vpn_setup'):
        fields = {key: st.text_input(label, value=values[key], key='vpn_field_' + key)
                  for key, label in labels.items()}
        for key, title in [('VPN_LOCAL_ID', 'Local'), ('VPN_REMOTE_ID', 'Remote')]:
            saved_type, identity = split_ike_identity(values[key])
            kind = st.selectbox(title + ' IKE identity type', list(IDENTITY_TYPES),
                index=list(IDENTITY_TYPES).index(saved_type), format_func=IDENTITY_TYPES.__getitem__,
                key='vpn_identity_type_' + key,
                help=('Type WorkerXY presents; match what the peer expects.' if key == 'VPN_LOCAL_ID'
                      else 'Type the peer presents. Cisco key-id uses Key ID.')
                     + ' Automatic preserves existing names/IP addresses and explicit syntax.')
            text = st.text_input(title + ' IKE identity', value=identity,
                key='vpn_identity_value_' + key,
                help='Enter the identity value without a prefix when choosing FQDN or Key ID.')
            fields[key] = format_ike_identity(kind, text)
        st.caption('Select one or more complete algorithm suites for each protocol. Selection order sets preference; the peer must accept one of the selected suites.')
        for protocol in ('ike', 'esp'):
            name = 'VPN_' + protocol.upper() + '_PROPOSALS'
            options, selected = proposal_choices(protocol, values[name])
            choices = st.multiselect(protocol.upper() + ' algorithm suites', list(options),
                default=selected, format_func=options.__getitem__, key='vpn_field_' + name,
                help='Select fallback suites as needed. GCM and ChaCha20 include authentication; CBC suites include a separate integrity algorithm. ESP suites explicitly identify PFS behavior.')
            fields[name] = ','.join(choices)
        if any('sha1' in proposal for proposal in fields['VPN_IKE_PROPOSALS'].split(',')):
            st.warning('Selected IKE suites use SHA-1. The group 2/5 compatibility choices also use weak DH groups. Use these legacy settings only when required by the peer.')
        actions = ['none', 'trap', 'start']
        fields['VPN_START_ACTION'] = st.selectbox('Tunnel startup action', actions,
            index=actions.index(values.get('VPN_START_ACTION', 'none')))
        fields['VPN_HOST_ROUTING'] = 'true' if st.checkbox('Route this WorkerXY host to the remote VPN subnets',
            value=values['VPN_HOST_ROUTING'] == 'true', key='vpn_host_routing_enabled',
            help='For host-based WorkerXY on the same Linux Docker machine. Uses a protected Docker bridge source. Requires the one-time OS route helper; shared-namespace containers do not need it.') else 'false'
        st.caption('Management binds to loopback by default. For remote access, use a tunnel or a restricted management interface. Blank password fields preserve saved secrets.')
        secret_values = {}
        for key, label in [('psk', 'VPN pre-shared key'), ('admin_password', 'strongMan password'),
                           ('rabbitmq_password', 'RabbitMQ password')]:
            secret_values[key] = st.text_input(label, type='password', key='vpn_' + key,
                help='Configured; leave blank to retain.' if stored[key] else 'Required for initial setup.')
        submitted = st.form_submit_button('Save VPN settings')
    if submitted:
        try:
            if not fields['VPN_IKE_PROPOSALS'] or not fields['VPN_ESP_PROPOSALS']:
                raise VpnSetupError('Select at least one IKE suite and one ESP suite.')
            setup.save(fields, **secret_values)
            _clear_logs()
            st.session_state.pop('vpn_host_routes', None)
            st.session_state['vpn_saved'] = True
            st.session_state['vpn_clear_secrets'] = True
            st.rerun()
        except (VpnSetupError, OSError) as exc:
            st.error(str(exc) if isinstance(exc, VpnSetupError) else 'Could not save VPN settings.')
    if st.session_state.pop('vpn_saved', False):
        st.success('VPN settings saved.')
        st.warning('Saving does not change the running gateway. Select Start / apply gateway below to apply these settings.')
    initialized = (setup.directory / '.env.vpn').is_file()
    ready = initialized and all(stored.values())
    st.caption(f'Saved configuration: {setup.directory}')
    st.markdown('#### Gateway operations')
    st.caption('Save settings, then Start / apply gateway. Inspect loaded connections confirms configuration loading; Inspect active tunnels confirms negotiation. A healthy gateway does not prove either. Stop/disconnect interrupts consumers using this gateway.')
    if log_container is not None:
        st.info('Open VPN Logs beside VPN Setup to follow IKE/IPsec negotiation or read earlier gateway results.')
    apply = st.checkbox('Allow gateway or tunnel changes', key='vpn_allow_changes')
    operations = [('Validate configuration', 'validate'), ('Refresh gateway status', 'status'),
                  ('Inspect loaded connections', 'connections'),
                  ('Inspect active tunnels', 'tunnels'), ('Start / apply gateway', 'start'),
                  ('Connect tunnel', 'connect'), ('Disconnect tunnel', 'disconnect'), ('Stop gateway', 'stop')]
    rendered_attempt = False
    for label, action in operations:
        mutation = action in ('start', 'stop', 'connect', 'disconnect')
        complete_required = action in ('start', 'connect')
        if st.button(label, key='vpn_action_' + action,
                     disabled=not initialized or (complete_required and not ready) or (mutation and not apply)):
            try:
                if action == 'connect':
                    rendered_attempt = True
                    st.session_state['vpn_log_view'] = 'attempt'
                    with log_output:
                        _connect_with_log(setup)
                else:
                    if action in ('start', 'stop', 'disconnect'):
                        _clear_logs()
                    if action in ('stop', 'disconnect') and (setup.directory / 'host-route-owner').exists():
                        _host_route_action(setup, 'remove')
                    if action == 'start':
                        with st.status('Initializing VPN gateway', expanded=True) as initialization:
                            st.write('Applying saved settings and waiting for gateway health…')
                            result = setup.run(action)
                            initialization.update(label='VPN gateway ready', state='complete')
                        st.info('Gateway initialized. Use Connect tunnel to watch a bounded negotiation attempt. Automatic startup may already have initiated the tunnel; Inspect active tunnels shows its current state.')
                        _reconcile_host_routes(setup)
                    else:
                        with st.spinner('Working on the VPN gateway…'):
                            result = setup.run(action)
                    if action in ('status', 'connections', 'tunnels'):
                        st.code(result, language='text')
                    else:
                        st.success(result)
            except (VpnSetupError, OSError) as exc:
                st.error(str(exc) if isinstance(exc, VpnSetupError) else 'VPN operation could not access its saved files.')
    with st.expander('WorkerXY host routing', expanded=values['VPN_HOST_ROUTING'] == 'true'):
        from utils.vpn_host_routing import install_command
        st.caption('Plans come from the installed IPsec selectors and local Docker bridge. Existing foreign/conflicting routes are refused. Apply verifies the host route and preferred source, not whether a remote application responds.')
        st.code(install_command(setup.root), language='bash')
        st.caption('One-time OS administrator installation. No administrator password is collected by Streamlit.')
        for label, route_action in [('Inspect host routes', 'inspect'), ('Apply host routes', 'apply'), ('Remove owned host routes', 'remove')]:
            disabled = not initialized or (route_action != 'inspect' and not apply)
            if st.button(label, key='vpn_host_route_' + route_action, disabled=disabled):
                _host_route_action(setup, route_action)
        route_result = st.session_state.get('vpn_host_routes')
        if route_result:
            st.metric('Last host routing check', 'Ready' if route_result.get('ready') else 'Not ready')
            if route_result.get('routes'):
                st.json(route_result['routes'])
            if route_result.get('error'):
                st.warning(route_result['error'])
    attempt = st.session_state.get('vpn_attempt')
    if not rendered_attempt:
        with log_output:
            recent = st.session_state.get('vpn_recent_log')
            if st.session_state.get('vpn_log_view') == 'recent' and recent is not None:
                st.caption('Recent gateway negotiation — recorded snapshot, collection stopped')
                _stage_summary(recent['lines'], 'failed' if recent['reason'] else None, recorded=True)
                if recent['lines']:
                    st.code('\n'.join(recent['lines']), language='text')
                else:
                    st.info('No negotiation entries in the latest gateway messages. Use Connect tunnel for a new attempt.')
                if recent['reason']:
                    st.error(recent['reason'])
            elif attempt:
                st.caption(f"Last attempt: {attempt['phase']} · {attempt['elapsed']} seconds · log collection stopped")
                _stage_summary(attempt['lines'], attempt['status'])
                st.code('\n'.join(attempt['lines']), language='text')
                _attempt_result(attempt)
            else:
                _stage_summary([])
                st.info('No connection attempt captured in this session. Read recent gateway logs above, or use Connect tunnel in VPN Setup for live output.')
    with st.expander('Run from the Docker host'):
        st.code(setup.shell_command('validate') + '\n' + setup.shell_command('start'), language='bash')
        st.caption('To deploy WorkerXY through the tunnel, use the same Compose prefix with: -f docker-compose.vpn.app-ports.yml up -d --build workerxy. Application ports must be free. Do not mount the Docker socket into the packaged application solely to enable these controls.')
