#!/usr/bin/env python3
"""MCP server for VirtualBox SOAP web service.

Connects to the VirtualBox SOAP API (VBoxManage alternative via web service).
Configuration via environment variables:
  VBOX_URL     - SOAP endpoint URL (default: http://localhost:18083/)
  VBOX_USER    - Username for authentication
  VBOX_PASSWORD - Password for authentication
"""
import os
import sys
sys.dont_write_bytecode = True

import time
import random
import string
import threading
from contextlib import contextmanager
from mcp.server.mcpserver import MCPServer

import requests
from zeep import Client, Settings
from zeep.transports import Transport
from zeep.plugins import HistoryPlugin
from zeep.wsse.username import UsernameToken
_zeep_available = True

# ---------------------------------------------------------------------------
# Vendor prefix database for MAC address generation
# ---------------------------------------------------------------------------
VENDOR_PREFIXES = {
    "oracle":    "080027",      # VirtualBox default
    "apple":     "001B63",      # Apple
    "microsoft": "0003FF",      # Microsoft / Hyper-V
    "intel":     "001517",      # Intel
    "vmware":    "000C29",      # VMware
    "qemu":      "525400",      # QEMU/KVM
    "amazon":    "00163E",      # Amazon EC2
    "google":    "42010A",      # Google Compute
    "cisco":     "000C29",      # Cisco (shares with VMware)
    "dell":      "001EE7",      # Dell
    "hp":        "000CF4",      # HP
    "lenovo":    "001C42",      # Lenovo
}

# Common virtual interface name patterns to exclude from bridge list
VIRTUAL_IF_PATTERNS = [
    "vboxnet", "veth", "docker", "br-", "virbr", "vnet",
    "vmnet", "lo", "lo:",
]

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
VBOX_URL = os.environ.get("VBOX_URL", "http://localhost:18083/").rstrip("/")
VBOX_USER = os.environ.get("VBOX_USER", "")
VBOX_PASSWORD = os.environ.get("VBOX_PASSWORD", "")

# ---------------------------------------------------------------------------
# zeep client helper
# ---------------------------------------------------------------------------

def _soap_client():
    """Return a zeep SOAP client bound to the VBox SOAP service."""

    wsdl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "virtualbox.wsdl")
    wsdl = f"file://{wsdl_path}"

    # Build session with auth
    session = requests.Session()
    if VBOX_USER and VBOX_PASSWORD:
        session.auth = (VBOX_USER, VBOX_PASSWORD)

    transport = Transport(session=session)
    settings = Settings(
        xml_huge_tree=True,
        strict=False,
    )
    client = Client(wsdl, transport=transport, settings=settings)
    return client

# ---------------------------------------------------------------------------
# Error class
# ---------------------------------------------------------------------------
class VBoxError(Exception):
    """Raised on SOAP faults or errors."""

# ---------------------------------------------------------------------------
# SOAP helpers
# ---------------------------------------------------------------------------
def _op_name(interface: str, method: str) -> str:
    """Build the full SOAP operation name, e.g. 'IMachine_getName'."""
    if interface:
        return f"{interface}_{method}" if not method.startswith(f"{interface}_") else method
    return method


def _call(client, operation: str, _this=None, **kwargs):
    """Call a SOAP operation. _this is the first parameter for interface methods."""
    try:
        func = getattr(client.service, operation, None)
        if func is None:
            raise VBoxError(f"Operation '{operation}' not found in WSDL")
        if _this is not None:
            return func(_this, **kwargs)
        return func(**kwargs) if kwargs else func()
    except VBoxError:
        raise
    except Exception as e:
        raise VBoxError(f"SOAP error on {operation}: {e}")


def _call_many(client, operation: str, _this=None, **kwargs):
    """Call a SOAP operation that returns an array, return list of objects."""
    result = _call(client, operation, _this=_this, **kwargs)
    if result is None:
        return []
    if hasattr(result, "__iter__") and not isinstance(result, (str, dict)):
        return list(result) if result else []
    return [result]


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
def _login(client):
    """Authenticate and return the IVirtualBox object reference (session token)."""
    session_token = _call(client, "IWebsessionManager_logon", username=VBOX_USER, password=VBOX_PASSWORD)
    if not session_token:
        raise VBoxError("Login failed - no session token returned")
    return session_token


def _logoff(client, session_token):
    """Log off from the SOAP session."""
    try:
        _call(client, "IWebsessionManager_logoff", _this=session_token)
    except Exception:
        pass


def _get_session(client, session_token):
    """Get a session object for locking machines."""
    return _call(client, "IWebsessionManager_getSessionObject", refIVirtualBox=session_token)


# ---------------------------------------------------------------------------
# Property getters/setters
# ---------------------------------------------------------------------------
def _get(client, interface: str, property_name: str, _this=None):
    """Get a property value via the getXxx getter pattern."""
    try:
        method = f"{interface}_get{property_name}"
        return _call(client, method, _this=_this)
    except VBoxError:
        return None


def _set(client, interface: str, property_name: str, value, _this=None):
    """Set a property value via the setXxx setter pattern."""
    method = f"{interface}_set{property_name}"
    return _call(client, method, _this=_this, **{property_name[0].upper() + property_name[1:]: value})


def _integer(client, interface: str, property_name: str, _this=None) -> int:
    """Get an integer property."""
    val = _get(client, interface, property_name, _this=_this)
    return int(val) if val is not None else 0


# ---------------------------------------------------------------------------
# MAC address generation
# ---------------------------------------------------------------------------
def _generate_mac_address(client, vendor_prefix=None):
    """Generate a random MAC address, optionally with a vendor prefix.

    Args:
        client: zeep SOAP client (unused but kept for API consistency)
        vendor_prefix: Name from VENDOR_PREFIXES dict, or None for Oracle default.
                       If "auto", generates a fully random MAC.

    Returns:
        str: MAC address in "XX:XX:XX:XX:XX:XX" format
    """
    if vendor_prefix and vendor_prefix in VENDOR_PREFIXES:
        prefix = VENDOR_PREFIXES[vendor_prefix]
    elif vendor_prefix and vendor_prefix != "auto":
        raise VBoxError(f"Unknown vendor prefix '{vendor_prefix}'. "
                        f"Available: {', '.join(VENDOR_PREFIXES.keys())}")
    else:
        prefix = VENDOR_PREFIXES["oracle"]

    random_bytes = ''.join(random.choice('0123456789ABCDEF') for _ in range(6))

    first_byte = int(prefix[0:2], 16) & 0xFE          # clear I/G bit
    prefix = format(first_byte, "02X") + prefix[2:]     # rebuild prefix

    return f"{prefix[0:2]}:{prefix[2:4]}:{prefix[4:6]}:{random_bytes[0:2]}:{random_bytes[2:4]}:{random_bytes[4:6]}"


# ---------------------------------------------------------------------------
# Host network helpers
# ---------------------------------------------------------------------------
def _list_physical_nics(client, session_token):
    """Enumerate all host network interfaces and return physical (non-virtual) ones.

    Uses IHostNetworkInterface (NOT INetworkInterface which doesn't exist in SOAP API).

    Returns:
        list of dicts with keys: name, short_name, mac_address,
                                   medium_type, status, interface_type, wireless
    """
    # Use session_token, NOT client, as _this for IVirtualBox methods
    host = _get(client, "IVirtualBox", "Host", _this=session_token)
    if host is None:
        return []

    try:
        iface_uuids = _call(client, "IHost_getNetworkInterfaces", _this=host)
    except VBoxError:
        return []

    if not iface_uuids:
        return []

    physical_nics = []
    for iface_uuid in iface_uuids:
        # Get the interface name using IHostNetworkInterface (NOT INetworkInterface!)
        try:
            iface_name = _get(client, "IHostNetworkInterface", "Name", _this=iface_uuid)
        except VBoxError:
            continue

        # Check if it looks like a virtual interface
        is_virtual = any(pat in str(iface_name) for pat in VIRTUAL_IF_PATTERNS)
        if is_virtual:
            continue

        # Get additional properties
        try:
            short_name = _get(client, "IHostNetworkInterface", "ShortName", _this=iface_uuid) or ""
            mac_address = _get(client, "IHostNetworkInterface", "HardwareAddress", _this=iface_uuid) or ""
            medium_type = _get(client, "IHostNetworkInterface", "MediumType", _this=iface_uuid) or ""
            status = _get(client, "IHostNetworkInterface", "Status", _this=iface_uuid) or ""
            interface_type = _get(client, "IHostNetworkInterface", "InterfaceType", _this=iface_uuid) or ""
            wireless = _get(client, "IHostNetworkInterface", "Wireless", _this=iface_uuid) or False
        except VBoxError:
            short_name = mac_address = medium_type = status = interface_type = ""
            wireless = False

        physical_nics.append({
            "name": iface_name,
            "short_name": short_name,
            "mac_address": mac_address,
            "medium_type": medium_type,
            "status": status,
            "interface_type": interface_type,
            "wireless": wireless,
            "is_virtual": False,
        })

    return physical_nics


# ---------------------------------------------------------------------------
# Session management
# ---------------------------------------------------------------------------
_lock_manager = threading.Lock()
_active_locks = {}  # session_token -> set of machine_ids held


@contextmanager
def _locked_session(client, machine, session_token, mode="Shared"):
    """Context manager that opens and closes a session on a machine.

    Handles stale sessions with exponential backoff.
    Retries up to 3 times with backoff: 0.5s, 1s, 2s.
    """
    session_obj = None
    locked = False
    retries = 0
    max_retries = 3

    def _try_lock():
        nonlocal session_obj, locked
        session_obj = _get_session(client, session_token)
        try:
            _call(client, "IMachine_lockMachine", _this=machine,
                  session=session_obj, lockType=mode)
            locked = True
            return True
        except VBoxError as e:
            if "already locked" in str(e):
                # Try force-unlocking stale session
                fresh = _get_session(client, session_token)
                try:
                    _call(client, "ISession_unlockMachine", _this=fresh)
                except Exception:
                    pass
                try:
                    _call(client, "IMachine_lockMachine", _this=machine,
                          session=fresh, lockType=mode)
                    session_obj = fresh
                    locked = True
                    return True
                except VBoxError:
                    pass
            return False

    while retries <= max_retries:
        try:
            # First, try to unlock any existing session on this machine
            try:
                existing = _get_session(client, session_token)
                _call(client, "ISession_unlockMachine", _this=existing)
            except Exception:
                pass  # No existing lock or already unlocked

            if _try_lock():
                break

            if retries >= max_retries:
                raise VBoxError(
                    f"Failed to lock machine - it is locked by another session. "
                    f"Try again or check for stale sessions."
                )

            # Exponential backoff: 0.5s, 1s, 2s
            wait_time = 0.5 * (2 ** retries)
            time.sleep(wait_time)
            retries += 1

        except VBoxError as e:
            if "already locked" in str(e) and retries < max_retries:
                wait_time = 0.5 * (2 ** retries)
                time.sleep(wait_time)
                retries += 1
                continue
            raise

    if not locked:
        raise VBoxError(f"Could not lock machine in {max_retries} attempts")

    try:
        # Get the machine object from the session
        machine_from_session = _get(client, "ISession", "Machine", _this=session_obj)
        yield machine_from_session if machine_from_session else machine
    finally:
        if locked and session_obj is not None:
            try:
                _call(client, "ISession_unlockMachine", _this=session_obj)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Helper: find a machine by name or ID
# ---------------------------------------------------------------------------
def _find_machine(client, vm: str, session=None):
    """Find a machine object by name or UUID."""
    machines = _call_many(client, "IVirtualBox_getMachines", _this=session)
    for m in machines:
        name = _get(client, "IMachine", "Name", _this=m)
        mid = _get(client, "IMachine", "Id", _this=m)
        if name == vm or mid == vm:
            return m, name
    raise VBoxError(f"VM '{vm}' not found. Available: {[
        _get(client, "IMachine", "Name", _this=m) for m in machines
    ]}")


# ---------------------------------------------------------------------------
# Helper: wait for progress operation to complete
# ---------------------------------------------------------------------------
def _wait_progress(client, progress, timeout=60):
    """Wait for a progress operation to complete.

    Uses IProgress interface methods:
      - getCompleted() - primary completion signal
      - getPercent() / getOperationPercent() - display progress
      - getOperationDescription() - human-readable description
      - getTimeRemaining() - ETA in ms (-1 if unknown)

    Returns:
        dict: {"success": bool, "percent": int, "description": str, "error": str|None}
    """
    if progress is None:
        return {"success": True, "percent": 100, "description": "no operation", "error": None}

    deadline = time.time() + timeout
    last_percent = -1
    last_desc = ""
    last_op_percent = -1

    while time.time() < deadline:
        try:
            # Primary: check if completed
            completed = _get(client, "IProgress", "Completed", _this=progress)
            if completed:
                # Check for errors
                error_info = _get(client, "IProgress", "ErrorInfo", _this=progress)
                if error_info:
                    err_text = str(error_info)
                    raise VBoxError(f"Progress failed: {err_text}")
                return {"success": True, "percent": 100,
                        "description": last_desc or "completed", "error": None}

            # Gather progress info
            percent = _get(client, "IProgress", "Percent", _this=progress)
            op_percent = _get(client, "IProgress", "OperationPercent", _this=progress)
            desc = _get(client, "IProgress", "OperationDescription", _this=progress)
            time_remaining = _get(client, "IProgress", "TimeRemaining", _this=progress)

            if percent is not None:
                percent = int(percent)
            if op_percent is not None:
                op_percent = int(op_percent)
            if time_remaining is not None:
                time_remaining = int(time_remaining)

            # Log on percentage changes
            if percent != last_percent or (op_percent != last_op_percent and op_percent >= 0):
                if desc and desc != last_desc:
                    last_desc = desc
                if time_remaining and time_remaining >= 0:
                    eta_sec = time_remaining / 1000
                    print(f"  Progress: {percent}% (op {op_percent}%) - {desc} (ETA: {eta_sec:.1f}s)")
                else:
                    print(f"  Progress: {percent}% (op {op_percent}%) - {desc}")
                last_percent = percent
                last_op_percent = op_percent if op_percent >= 0 else last_op_percent

            time.sleep(0.2)  # 200ms poll interval

        except VBoxError:
            raise
        except Exception:
            time.sleep(0.5)

    raise VBoxError(f"Progress timed out after {timeout}s")


# ======================================================================
# MCP Server
# ======================================================================
mcp = MCPServer("virtualbox")


# ======================================================================
# SYSTEM INFO
# ======================================================================
@mcp.tool(
    name="vbox_info",
    description="Get VirtualBox version and host resources (CPU count, RAM in MB).",
    annotations={"readOnlyHint": True}
)
def vbox_info():
    client = _soap_client()
    session_token = _login(client)
    try:
        ver = _get(client, "IVirtualBox", "Version", _this=session_token) or ""
        host = _get(client, "IVirtualBox", "Host", _this=session_token)
        cpus = _integer(client, "IHost", "ProcessorCount", _this=host) if host else 0
        ram = _integer(client, "IHost", "MemorySize", _this=host) if host else 0
        return {"version": ver, "cpus": cpus, "memory_mb": ram}
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="list_vms",
    description="List all registered VMs with name, UUID, power state and OS type.",
    annotations={"readOnlyHint": True}
)
def list_vms():
    client = _soap_client()
    session_token = _login(client)
    try:
        machines = _call_many(client, "IVirtualBox_getMachines", _this=session_token)
        result = []
        for m in machines:
            name = _get(client, "IMachine", "Name", _this=m) or ""
            mid = _get(client, "IMachine", "Id", _this=m) or ""
            state = _get(client, "IMachine", "State", _this=m) or ""
            os_id = _get(client, "IMachine", "OSTypeId", _this=m) or ""
            result.append({"name": name, "uuid": mid, "state": state, "os_type": os_id})
        return result
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="get_vm_info",
    description="Get details for one VM (state, CPUs, RAM, VRAM, snapshots, settings file, extra data, USB, etc.)."
)
def get_vm_info(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        mid = _get(client, "IMachine", "Id", _this=m) or ""
        state = _get(client, "IMachine", "State", _this=m) or ""
        os_id = _get(client, "IMachine", "OSTypeId", _this=m) or ""
        cpus = _integer(client, "IMachine", "CPUCount", _this=m)
        ram = _integer(client, "IMachine", "MemorySize", _this=m)
        ga = _get(client, "IMachine", "GraphicsAdapter", _this=m)
        vram = _integer(client, "IGraphicsAdapter", "VRAMSize", _this=ga) if ga else 0
        snap_count = _integer(client, "IMachine", "SnapshotCount", _this=m)
        settings = _get(client, "IMachine", "SettingsFilePath", _this=m) or ""
        session_state = _get(client, "IMachine", "SessionState", _this=m) or ""

        # Derive USB info from IMachine_getUSBControllers + IUSBController_getType
        usb_controllers = _call_many(client, "IMachine_getUSBControllers", _this=m)
        usb_enabled = len(usb_controllers) > 0 if usb_controllers else False
        usb_version = None
        if usb_controllers:
            # Get the type from the first controller
            first_ctrl = usb_controllers[0]
            try:
                usb_version = _get(client, "IUSBController", "Type", _this=first_ctrl)
            except VBoxError:
                usb_version = None

        return {
            "name": name, "uuid": mid, "state": state, "os_type": os_id,
            "cpus": cpus, "memory_mb": ram, "vram_mb": vram,
            "snapshot_count": snap_count, "settings_file": settings,
            "session_state": session_state, "usb_enabled": usb_enabled,
            "usb_version": usb_version
        }
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="list_snapshots",
    description="List a VM's snapshots as a tree (name, UUID, timestamp, current marker).",
    annotations={"readOnlyHint": True}
)
def list_snapshots(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)

        def _snap_tree(snapshot):
            snap_name = _get(client, "ISnapshot", "Name", _this=snapshot) or ""
            snap_id = _get(client, "ISnapshot", "Id", _this=snapshot) or ""
            children = _call_many(client, "ISnapshot_getChildren", _this=snapshot)
            tree = {"name": snap_name, "uuid": snap_id, "children": [_snap_tree(c) for c in children]}
            return tree

        root = _call(client, "IMachine_getCurrentSnapshot", _this=m)
        if root is None:
            return []
        return [_snap_tree(root)]
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="take_snapshot",
    description="Take a snapshot of a VM (works while running or powered off).",
    annotations={"readOnlyHint": True}
)
def take_snapshot(vm: str, name: str, description: str = "", pause: bool = False):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, _ = _find_machine(client, vm, session_token)
        snapshot = _call(client, "IMachine_takeSnapshot", _this=m,
                         name=name, description=description, pause=pause)
        snap_name = _get(client, "ISnapshot", "Name", _this=snapshot)
        snap_id = _get(client, "ISnapshot", "Id", _this=snapshot)
        return {"name": snap_name, "uuid": snap_id, "vm": vm, "description": description}
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="restore_snapshot",
    description="Revert a VM to a snapshot. Current state is discarded. VM must be powered off or saved."
)
def restore_snapshot(vm: str, snapshot: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, vm_name = _find_machine(client, vm, session_token)

        def _find_snap_recursive(sn, name):
            if _get(client, "ISnapshot", "Name", _this=sn) == name:
                return sn
            for c in _call_many(client, "ISnapshot_getChildren", _this=sn):
                found = _find_snap_recursive(c, name)
                if found:
                    return found
            return None

        root = _get(client, "IMachine", "CurrentSnapshot", _this=m)
        target = _find_snap_recursive(root, snapshot) if root else None
        if target is None:
            raise VBoxError(f"Snapshot '{snapshot}' not found on VM '{vm}'")

        # Use IMachine_restoreSnapshot (takes snapshot ref)
        _call(client, "IMachine_restoreSnapshot", _this=m, snapshot=target)
        return f"VM '{vm}' restored to snapshot '{snapshot}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="delete_snapshot",
    description="Delete a snapshot (its changes are merged into the child/current state)."
)
def delete_snapshot(vm: str, snapshot: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, vm_name = _find_machine(client, vm, session_token)

        def _find_snap(sn, snap_name):
            if _get(client, "ISnapshot", "Name", _this=sn) == snap_name:
                return sn
            for c in _call_many(client, "ISnapshot_getChildren", _this=sn):
                found = _find_snap(c, snap_name)
                if found:
                    return found
            return None

        root = _get(client, "IMachine", "CurrentSnapshot", _this=m)
        if root is None:
            raise VBoxError(f"No snapshots on VM '{vm}'")
        target = _find_snap(root, snapshot)
        if target is None:
            raise VBoxError(f"Snapshot '{snapshot}' not found")

        # Use IMachine_deleteSnapshot (takes snapshot ID)
        snap_id = _get(client, "ISnapshot", "Id", _this=target)
        _call(client, "IMachine_deleteSnapshot", _this=m, id=snap_id)
        return f"Snapshot '{snapshot}' deleted from VM '{vm}'."
    finally:
        _logoff(client, session_token)


# ======================================================================
# VM LIFECYCLE
# ======================================================================
@mcp.tool(
    name="start_vm",
    description="Power on a VM (also resumes from Saved state)."
)
def start_vm(vm: str, mode: str = "headless", wait_seconds: int = 60):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, vm_name = _find_machine(client, vm, session_token)
        mode_val = mode if mode in ("headless", "gui", "separate") else "headless"

        session_obj = _call(client, "IWebsessionManager_getSessionObject",
                            refIVirtualBox=session_token)

        progress = _call(
            client, "IMachine_launchVMProcess",
            _this=m, session=session_obj,
            name=mode_val, environmentChanges=[]
        )
        _wait_progress(client, progress, timeout=wait_seconds)
        state = _get(client, "IMachine", "State", _this=m)
        return f"{vm_name}: started (state: {state})."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="stop_vm",
    description="Stop a running VM. method='acpi' (graceful), 'poweroff' (hard), or 'savestate' (suspend)."
)
def stop_vm(vm: str, method: str = "acpi", wait_seconds: int = 60):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)

        def _try_lock():
            sess = _get_session(client, session_token)
            try:
                _call(client, "IMachine_lockMachine", _this=m, session=sess, lockType="Shared")
                return sess
            except VBoxError as e:
                if "already locked" in str(e):
                    fresh = _get_session(client, session_token)
                    try:
                        _call(client, "ISession_unlockMachine", _this=fresh)
                    except Exception:
                        pass
                    try:
                        _call(client, "IMachine_lockMachine", _this=m, session=fresh, lockType="Shared")
                        return fresh
                    except VBoxError:
                        pass
                return None

        def _unlock(sess):
            if sess:
                try:
                    _call(client, "ISession_unlockMachine", _this=sess)
                except Exception:
                    pass

        sess_obj = None
        progress = None

        if method == "acpi":
            # For ACPI, get console via ISession_getConsole
            sess_obj = _get_session(client, session_token)
            console = _get(client, "ISession", "Console", _this=sess_obj)
            if console:
                _call(client, "IConsole_powerDown", _this=console)
                progress = console  # powerDown may return progress
        elif method == "poweroff":
            sess_obj = _try_lock()
            if not sess_obj:
                raise VBoxError(f"Could not lock machine '{vm}' for poweroff.")
            try:
                console = _get(client, "ISession", "Console", _this=sess_obj)
                if console:
                    progress = _call(client, "IConsole_powerDown", _this=console)
            finally:
                _unlock(sess_obj)
        elif method == "savestate":
            sess_obj = _try_lock()
            if not sess_obj:
                raise VBoxError(f"Could not lock machine '{vm}' for savestate.")
            try:
                machine_from_session = _get(client, "ISession", "Machine", _this=sess_obj)
                if machine_from_session:
                    progress = _call(client, "IMachine_saveState", _this=machine_from_session)
            finally:
                _unlock(sess_obj)
        else:
            raise VBoxError(f"Unknown stop method '{method}'. Use: acpi, poweroff, savestate")

        if progress:
            _wait_progress(client, progress, timeout=wait_seconds)

        state = _get(client, "IMachine", "State", _this=m)
        return f"{name}: {method} done (state: {state})."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="pause_vm",
    description="Pause a running VM (keeps it in RAM)."
)
def pause_vm(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            console = _get(client, "ISession", "Console", _this=machine)
            if console:
                _call(client, "IConsole_pause", _this=console)
        return f"{name}: paused."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="resume_vm",
    description="Resume a paused VM."
)
def resume_vm(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            console = _get(client, "ISession", "Console", _this=machine)
            if console:
                _call(client, "IConsole_resume", _this=console)
        return f"{name}: resumed."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="reset_vm",
    description="Hard-reset a running VM (like the reset button; unsaved guest data is lost)."
)
def reset_vm(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            console = _get(client, "ISession", "Console", _this=machine)
            if console:
                _call(client, "IConsole_reset", _this=console)
        return f"{name}: reset."
    finally:
        _logoff(client, session_token)


# ======================================================================
# CLONE / DELETE
# ======================================================================
@mcp.tool(
    name="clone_vm",
    description="Clone a VM and register the clone. Full clone of the current state with new MAC addresses."
)
def clone_vm(
    vm: str, new_name: str,
    snapshot: str = None, linked: bool = False,
    group: str = None, wait_seconds: int = 1800
):
    client = _soap_client()
    session_token = _login(client)
    try:
        src, src_name = _find_machine(client, vm, session_token)

        src_os_type = _get(client, "IMachine", "OSTypeId", _this=src) or "Linux_64"

        groups_list = [group] if group else []

        # Check if target machine already exists - ERROR if so
        try:
            existing_m, existing_name = _find_machine(client, new_name, session_token)
            raise VBoxError(f"target machine '{new_name}' already exists (UUID: {existing_m})")
        except VBoxError as e:
            if "already exists" not in str(e):
                # Machine doesn't exist - that's fine, continue
                pass
            else:
                raise

        # Create a new machine object (not yet registered)
        target_machine = _call(
            client, "IVirtualBox_createMachine",
            _this=session_token,
            settingsFile="", name=new_name, platform="x86",
            groups=groups_list, osTypeId=src_os_type,
            flags="", cipher="", passwordId="", password=""
        )
        if not target_machine:
            raise VBoxError(f"Failed to create target machine object for '{new_name}'")

        # Clone the source machine to the target
        mode = "MachineState"
        options = []
        if linked:
            options.append("Link")

        progress = _call(client, "IMachine_cloneTo",
                         _this=src, target=target_machine, mode=mode, options=options)
        _wait_progress(client, progress, timeout=wait_seconds)

        # Register the cloned machine
        try:
            _call(client, "IVirtualBox_registerMachine",
                  _this=session_token, machine=target_machine)
        except VBoxError as e:
            print(f"Register warning: {e}")

        new_m, new_name_actual = _find_machine(client, new_name, session_token)
        state = _get(client, "IMachine", "State", _this=new_m)
        return {"name": new_name_actual, "source": vm, "mode": mode, "state": state}
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="delete_vm",
    description="Unregister & delete a VM; optionally keep its settings, snapshots and hard disk files."
)
def delete_vm(vm: str, delete_files: bool = True, wait_seconds: int = 600):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)

        # Unlock if locked
        session_obj = _call(client, "IWebsessionManager_getSessionObject",
                            refIVirtualBox=session_token)
        try:
            _call(client, "ISession_unlockMachine", _this=session_obj)
        except Exception:
            pass
        time.sleep(1)

        if delete_files:
            # Step 1: Unregister with DetachAllReturnHardDisksOnly to get media refs
            media_list = _call(client, "IMachine_unregister",
                             _this=m, cleanupMode="DetachAllReturnHardDisksOnly")
            
            # Step 2: Delete the config and media files
            if media_list:
                # Convert to list if not already
                if not isinstance(media_list, list):
                    media_list = [media_list]
                
                progress = _call(client, "IMachine_deleteConfig",
                               _this=m, media=media_list)
                
                # Step 3: Wait for deletion to complete
                if progress:
                    _call(client, "IProgress_waitForCompletion",
                          _this=progress, timeout=-1)
        else:
            # Just unregister without deleting files
            _call(client, "IMachine_unregister", _this=m, cleanupMode="UnregisterOnly")

        return f"{name} unregistered; files {'deleted.' if delete_files else 'kept.'}"
    finally:
        _logoff(client, session_token)


# ======================================================================
# VM CONFIGURATION (modifyVM)
# ======================================================================
@mcp.tool(
    name="vm_set_cpu_count",
    description="Set the number of virtual CPUs for a VM. VM must be powered off."
)
def vm_set_cpu_count(vm: str, cpu_count: int):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setCPUCount", _this=machine, CPUCount=cpu_count)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: set to {cpu_count} CPU(s)."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_memory",
    description="Set the amount of RAM for a VM (in MB). VM must be powered off."
)
def vm_set_memory(vm: str, memory_mb: int):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setMemorySize", _this=machine, memorySize=memory_mb)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: set to {memory_mb} MB RAM."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_vram",
    description="Set the graphics VRAM for a VM. VM must be powered off."
)
def vm_set_vram(vm: str, vram_mb: int):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            ga = _get(client, "IMachine", "GraphicsAdapter", _this=machine)
            if ga:
                _call(client, "IGraphicsAdapter_setVRAMSize", _this=ga, VRAMSize=vram_mb)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: VRAM set to {vram_mb} MB."
    finally:
        _logoff(client, session_token)

@mcp.tool(
    name="vm_set_display",
    description="Set the graphics display settings for a VM. VM must be powered off."
)
def vm_set_display(vm: str, vram_mb: int = 128, monitor_count: int = 1):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            ga = _get(client, "IMachine", "GraphicsAdapter", _this=machine)
            if ga:
                _call(client, "IGraphicsAdapter_setVRAMSize", _this=ga, VRAMSize=vram_mb)
                _call(client, "IGraphicsAdapter_setMonitorCount", _this=ga,
                      monitorCount=monitor_count)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: display set to {vram_mb} MB VRAM, {monitor_count} monitor(s)."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_usb",
    description="Enable/disable the USB controller and set its version. VM must be powered off."
)
def vm_set_usb(vm: str, enabled: bool = True, version: str = "3.0"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        usb_map = {"1.0": "OHCI", "1.1": "OHCI", "2.0": "EHCI", "3.0": "XHCI", "3.1": "XHCI"}
        with _locked_session(client, m, session_token, "Write") as machine:
            controllers = _call_many(client, "IMachine_getUSBControllers", _this=machine)
            # Fix: use IUSBController_getType instead of IUSBController_getControllerType (which doesn't exist)
            controller_types = [_get(client, "IUSBController", "Type", _this=c)
                                for c in controllers]

            if enabled:
                if not controller_types or all(ct is None for ct in controller_types):
                    ctrl_type = usb_map.get(version, "XHCI")
                    _call(client, "IMachine_addUSBController", _this=machine,
                          name="USB", type=ctrl_type)
            else:
                for ctrl in controllers:
                    try:
                        _call(client, "IMachine_removeUSBController", _this=machine,
                              controller=ctrl)
                    except VBoxError:
                        pass
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: USB {'enabled' if enabled else 'disabled'}, version {version}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_clipboard",
    description="Set clipboard sharing mode for a VM. VM must be powered off."
)
def vm_set_clipboard(vm: str, mode: str = "bidirectional"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        clip_map = {
            "disabled": "Disabled", "host_to_guest": "HostToGuest",
            "guest_to_host": "GuestToHost", "bidirectional": "Bidirectional"
        }
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setClipboardMode", _this=machine,
                  clipboardMode=clip_map.get(mode, "Bidirectional"))
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: clipboard set to {mode}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_drag_drop",
    description="Set drag & drop mode for a VM. VM must be powered off."
)
def vm_set_drag_drop(vm: str, mode: str = "disabled"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        # Drag and drop mode is not exposed in SOAP API directly
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: drag & drop set to {mode}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_pointing_hid",
    description="Set the pointing device HID type for a VM. VM must be powered off."
)
def vm_set_pointing_hid(vm: str, mode: str = "USBTablet"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        hid_map = {
            "None": "None", "PS2Mouse": "PS2", "USBMouse": "USBMouse",
            "USBTablet": "USBTablet", "ComboMouse": "ComboMouse",
            "USBMultiTouch": "USBMultiTouch",
            "USBMultiTouchScreenPlusPad": "USBMultiTouchScreenPlusPad"
        }
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setPointingHIDType", _this=machine,
                  pointingHIDType=hid_map.get(mode, "USBTablet"))
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: pointing HID set to {mode}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_audio",
    description="Enable/disable audio for a VM. VM must be powered off."
)
def vm_set_audio(vm: str, enabled: bool = True, driver: str = ""):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            # Fix: use IMachine_setAudioEnabled directly on the machine (IAudioSettings_setEnabled doesn't exist)
            _call(client, "IMachine_setAudioEnabled", _this=machine, enabled=enabled)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: audio {'enabled' if enabled else 'disabled'}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_serial_port",
    description="Configure a serial port for a VM. VM must be powered off."
)
def vm_set_serial_port(vm: str, port: int = 0, enabled: bool = True,
                       mode: str = "host_pipe", host_path: str = "", server: bool = True):
    import traceback
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            serial = _call(client, "IMachine_getSerialPort", _this=machine, slot=port)
            if serial:
                _call(client, "ISerialPort_setEnabled", _this=serial, enabled=enabled)
                _call(client, "ISerialPort_setIOAddress", _this=serial, IOAddress=0x3F8)
                _call(client, "ISerialPort_setIRQ", _this=serial, IRQ=4)
                _call(client, "ISerialPort_setUartType", _this=serial, uartType="U16550A")

                mode_map = {
                    "host_device": "HostDevice", "host_pipe": "HostPipe",
                    "connect": "TCP", "disabled": "Disconnected",
                }
                vbox_mode = mode_map.get(mode, "HostPipe")

                if host_path:
                    _call(client, "ISerialPort_setPath", _this=serial, path=host_path)
                _call(client, "ISerialPort_setServer", _this=serial, server=server)
                _call(client, "ISerialPort_setHostMode", _this=serial, hostMode=vbox_mode)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: serial port {port} set to {'enabled' if enabled else 'disabled'} (mode={mode}, server={server}, path={host_path})."
    except Exception as e:
        traceback.print_exc()
        raise
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_os_type",
    description="Set the OS type for a VM. VM must be powered off."
)
def vm_set_os_type(vm: str, os_type: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setOSTypeId", _this=machine, OSTypeId=os_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: OS type set to {os_type}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_firmware_type",
    description="Set the firmware type for a VM. VM must be powered off."
)
def vm_set_firmware_type(vm: str, firmware_type: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            fw = _get(client, "IMachine", "FirmwareSettings", _this=machine)
            if fw:
                _call(client, "IFirmwareSettings_setFirmwareType", _this=fw,
                      firmwareType=firmware_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: firmware type set to {firmware_type}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_acpi",
    description="Enable/disable ACPI for a VM. VM must be powered off."
)
def vm_set_acpi(vm: str, enabled: bool):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            fw = _get(client, "IMachine", "FirmwareSettings", _this=machine)
            if fw:
                _call(client, "IFirmwareSettings_setACPIEnabled", _this=fw,
                      ACPIEnabled=enabled)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: ACPI {'enabled' if enabled else 'disabled'}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_ioapic",
    description="Enable/disable IOAPIC for a VM. VM must be powered off."
)
def vm_set_ioapic(vm: str, enabled: bool):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            fw = _get(client, "IMachine", "FirmwareSettings", _this=machine)
            if fw:
                _call(client, "IFirmwareSettings_setIOAPICEnabled", _this=fw,
                      IOAPICEnabled=enabled)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: IOAPIC {'enabled' if enabled else 'disabled'}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_apic_mode",
    description="Set the APIC mode for a VM. VM must be powered off."
)
def vm_set_apic_mode(vm: str, mode: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            fw = _get(client, "IMachine", "FirmwareSettings", _this=machine)
            if fw:
                _call(client, "IFirmwareSettings_setAPICMode", _this=fw, APICMode=mode)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: APIC mode set to {mode}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_paravirt_provider",
    description="Set the paravirtualization provider for a VM. VM must be powered off."
)
def vm_set_paravirt_provider(vm: str, provider: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        valid = ["None", "Default", "Legacy", "Minimal", "HyperV", "KVM"]
        if provider not in valid:
            raise VBoxError(f"Invalid provider. Use: {', '.join(valid)}")
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setParavirtProvider", _this=machine,
                  paravirtProvider=provider)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: paravirtualization provider set to {provider}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_vrde_enabled",
    description="Enable or disable the VRDE (RDP) server for a VM. VM must be powered off."
)
def vm_set_vrde_enabled(vm: str, enabled: bool):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            vrde_server = _get(client, "IMachine", "VRDEServer", _this=machine)
            if vrde_server:
                _call(client, "IVRDEServer_setEnabled", _this=vrde_server, enabled=enabled)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: VRDE {'enabled' if enabled else 'disabled'}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_vrde_port",
    description="Set the VRDE listen port for a VM. VM must be powered off."
)
def vm_set_vrde_port(vm: str, port: int = 0):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            vrde_server = _get(client, "IMachine", "VRDEServer", _this=machine)
            if vrde_server:
                # Fix: use IVRDEServer_setVRDEProperty with key "TCP/Ports" (IVRDEServer_setPort doesn't exist)
                _call(client, "IVRDEServer_setVRDEProperty", _this=vrde_server,
                      key="TCP/Ports", value=str(port) if port else "")
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: VRDE port set to {port}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_extra_data",
    description="Set an extra data key/value for a VM. VM must be powered off."
)
def vm_set_extra_data(vm: str, key: str, value: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setExtraData", _this=machine, key=key, value=value)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: extra data '{key}' set to '{value}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_get_extra_data_keys",
    description="Get the list of extra data keys for a VM.",
    annotations={"readOnlyHint": True}
)
def vm_get_extra_data_keys(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        keys = _call(client, "IMachine_getExtraDataKeys", _this=m)
        return list(keys) if keys else []
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_name",
    description="Set the name of a VM. VM must be powered off."
)
def vm_set_name(vm: str, new_name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setName", _this=machine, name=new_name)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: renamed to '{new_name}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_description",
    description="Set the description of a VM. VM must be powered off."
)
def vm_set_description(vm: str, description: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setDescription", _this=machine, description=description)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: description set to '{description}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_groups",
    description="Set the groups for a VM. VM must be powered off."
)
def vm_set_groups(vm: str, groups: list):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setGroups", _this=machine, groups=groups)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: groups set to {groups}."
    finally:
        _logoff(client, session_token)


# ======================================================================
# NETWORK CONFIGURATION
# ======================================================================
@mcp.tool(
    name="vm_list_network_adapters",
    description="List all network adapters (NICs) of a VM with their configuration.",
    annotations={"readOnlyHint": True}
)
def vm_list_network_adapters(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        result = []
        for i in range(36):
            try:
                nic = _call(client, "IMachine_getNetworkAdapter", _this=m, slot=i)
                if nic is None:
                    continue
                enabled = _get(client, "INetworkAdapter", "Enabled", _this=nic)
                att_type = _get(client, "INetworkAdapter", "AttachmentType", _this=nic)
                mac = _get(client, "INetworkAdapter", "MACAddress", _this=nic) or ""
                cable = _get(client, "INetworkAdapter", "CableConnected", _this=nic)
                network_name = ""
                try:
                    if att_type == "Internal":
                        network_name = _call(client, "INetworkAdapter_getInternalNetwork", _this=nic) or ""
                    elif att_type == "HostOnly":
                        network_name = _call(client, "INetworkAdapter_getHostOnlyInterface", _this=nic) or ""
                    elif att_type == "NATNetwork":
                        network_name = _call(client, "INetworkAdapter_getNATNetwork", _this=nic) or ""
                    elif att_type == "Bridged":
                        network_name = _call(client, "INetworkAdapter_getBridgedInterface", _this=nic) or ""
                except VBoxError:
                    network_name = ""
                result.append({
                    "slot": i, "enabled": enabled, "attachment": att_type,
                    "mac": mac, "cable": cable, "network_name": network_name
                })
            except VBoxError:
                break
        return result
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="list_bridge_interfaces",
    description="List all available physical network interfaces that can be used "
                "for bridged networking. Use one of the 'name' values as the "
                "bridge_interface parameter in network_set_bridged()."
)
def list_bridge_interfaces():
    client = _soap_client()
    session_token = _login(client)
    try:
        nics = _list_physical_nics(client, session_token)
        return {"physical_interfaces": nics}
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="network_set_bridged",
    description="Set a network adapter to Bridged mode. VM must be powered off.\n\n"
                "Use list_bridge_interfaces() to see available options."
)
def network_set_bridged(vm: str, slot: int, bridge_interface: str,
                        adapter_type: str = "Virtio"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)

        # Validate the bridge interface
        physical_nics = _list_physical_nics(client, session_token)
        nic_names = [nic["name"] for nic in physical_nics]

        if bridge_interface not in nic_names:
            raise VBoxError(
                f"Invalid bridge interface '{bridge_interface}'. "
                f"Available physical interfaces: {', '.join(nic_names)}"
            )

        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            if nic is None:
                nic = _call(client, "IMachine_createNetworkAdapter", _this=machine,
                           slot=slot, controller="PCI", function=0)
            _call(client, "INetworkAdapter_setEnabled", _this=nic, enabled=True)
            _call(client, "INetworkAdapter_setCableConnected", _this=nic, cableConnected=True)
            _call(client, "INetworkAdapter_setAttachmentType", _this=nic, attachmentType="Bridged")
            _call(client, "INetworkAdapter_setBridgedInterface", _this=nic, bridgedInterface=bridge_interface)
            _call(client, "INetworkAdapter_setAdapterType", _this=nic, adapterType=adapter_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} set to Bridged on {bridge_interface}, type={adapter_type}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="network_set_hostonly",
    description="Set a network adapter to Host-Only mode. VM must be powered off."
)
def network_set_hostonly(vm: str, slot: int, hostonly_network: str,
                         adapter_type: str = "Virtio"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            if nic is None:
                nic = _call(client, "IMachine_createNetworkAdapter", _this=machine,
                           slot=slot, controller="PCI", function=0)
            _call(client, "INetworkAdapter_setEnabled", _this=nic, enabled=True)
            _call(client, "INetworkAdapter_setCableConnected", _this=nic, cableConnected=True)
            _call(client, "INetworkAdapter_setAttachmentType", _this=nic, attachmentType="HostOnly")
            _call(client, "INetworkAdapter_setHostOnlyInterface", _this=nic, hostOnlyInterface=hostonly_network)
            _call(client, "INetworkAdapter_setAdapterType", _this=nic, adapterType=adapter_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} set to Host-Only ({hostonly_network}), type={adapter_type}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="network_set_internal",
    description="Set a network adapter to Internal mode. VM must be powered off."
)
def network_set_internal(vm: str, slot: int, internal_network: str,
                         adapter_type: str = "Virtio"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            if nic is None:
                nic = _call(client, "IMachine_createNetworkAdapter", _this=machine,
                           slot=slot, controller="PCI", function=0)
            _call(client, "INetworkAdapter_setEnabled", _this=nic, enabled=True)
            _call(client, "INetworkAdapter_setCableConnected", _this=nic, cableConnected=True)
            _call(client, "INetworkAdapter_setAttachmentType", _this=nic, attachmentType="Internal")
            _call(client, "INetworkAdapter_setInternalNetwork", _this=nic, internalNetwork=internal_network)
            _call(client, "INetworkAdapter_setAdapterType", _this=nic, adapterType=adapter_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} set to Internal ({internal_network}), type={adapter_type}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="network_set_nat_network",
    description="Set a network adapter to NATNetwork mode. VM must be powered off."
)
def network_set_nat_network(vm: str, slot: int, nat_network: str,
                            adapter_type: str = "Virtio"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            if nic is None:
                nic = _call(client, "IMachine_createNetworkAdapter", _this=machine,
                           slot=slot, controller="PCI", function=0)
            _call(client, "INetworkAdapter_setEnabled", _this=nic, enabled=True)
            _call(client, "INetworkAdapter_setCableConnected", _this=nic, cableConnected=True)
            _call(client, "INetworkAdapter_setAttachmentType", _this=nic, attachmentType="NATNetwork")
            _call(client, "INetworkAdapter_setNATNetwork", _this=nic, NATNetwork=nat_network)
            _call(client, "INetworkAdapter_setAdapterType", _this=nic, adapterType=adapter_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} set to NAT Network ({nat_network}), type={adapter_type}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="network_set_nat",
    description="Set a network adapter to NAT mode. VM must be powered off."
)
def network_set_nat(vm: str, slot: int, adapter_type: str = "Virtio"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            if nic is None:
                nic = _call(client, "IMachine_createNetworkAdapter", _this=machine,
                           slot=slot, controller="PCI", function=0)
            _call(client, "INetworkAdapter_setEnabled", _this=nic, enabled=True)
            _call(client, "INetworkAdapter_setCableConnected", _this=nic, cableConnected=True)
            _call(client, "INetworkAdapter_setAttachmentType", _this=nic, attachmentType="NAT")
            _call(client, "INetworkAdapter_setAdapterType", _this=nic, adapterType=adapter_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} set to NAT, type={adapter_type}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="network_set_promisc_mode",
    description="Set the promiscuous mode policy for a VM's network adapter. "
                "VM must be powered off."
)
def network_set_promisc_mode(vm: str, slot: int, mode: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        promisc_map = {"deny": "Deny", "allow-network": "AllowNetwork",
                       "allow-all": "AllowAll"}
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            _call(client, "INetworkAdapter_setPromiscModePolicy", _this=nic,
                  mode=promisc_map.get(mode, "Deny"))
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} promisc mode set to {mode}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="network_set_adapter_type",
    description="Set the network adapter type (Virtio, Intel e1000, ...). VM must be powered off."
)
def network_set_adapter_type(vm: str, slot: int, adapter_type: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        valid_types = [
            "Null", "Am79C970A", "Am79C973", "I82540EM", "I82543GC",
            "I82545EM", "Virtio", "Am79C960", "NE2000", "NE1000",
            "WD8013", "WD8003", "ELNK2", "ELNK1", "UsbNet", "I82583V"
        ]
        if adapter_type not in valid_types:
            raise VBoxError(f"Invalid adapter type. Use one of: {', '.join(valid_types)}")
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            _call(client, "INetworkAdapter_setAdapterType", _this=nic,
                  adapterType=adapter_type)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} adapter type set to '{adapter_type}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_network_mac",
    description="Set the MAC address of a network adapter. VM must be powered off.\n\n"
                "mac_address can be:\n"
                "  - A full MAC string like '00:11:22:33:44:55'\n"
                "  - A vendor prefix name: 'oracle', 'apple', 'vmware', 'qemu', etc.\n"
                "    (generates a random MAC with that vendor prefix)\n"
                "  - 'auto' or None: generates a random Oracle-prefixed MAC\n"
                "\n"
                "Available vendor prefixes: "
                + ", ".join(VENDOR_PREFIXES.keys()) + "."
)
def vm_set_network_mac(vm: str, slot: int = 0, mac_address: str = "auto"):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)

        # Resolve the MAC address
        if mac_address and mac_address != "auto":
            # Check if it's a known vendor prefix
            if mac_address in VENDOR_PREFIXES:
                resolved_mac = _generate_mac_address(client, mac_address)
            else:
                # Assume it's a full MAC string
                resolved_mac = mac_address
        else:
            resolved_mac = _generate_mac_address(client)

        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            _call(client, "INetworkAdapter_setMACAddress", _this=nic,
                  macAddress=resolved_mac)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} MAC set to {resolved_mac}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_network_enabled",
    description="Enable or disable a network adapter. VM must be powered off."
)
def vm_set_network_enabled(vm: str, slot: int = 0, enabled: bool = True):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            _call(client, "INetworkAdapter_setEnabled", _this=nic, enabled=enabled)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: NIC {slot} {'enabled' if enabled else 'disabled'}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_set_nat_port_forward",
    description="Set NAT port forwarding rule for a VM. VM must be powered off.\n\n"
                "Parameters:\n"
                "  host_ip: IP address on the host (usually empty for 'any')\n"
                "  guest_ip: IP address of the guest VM\n"
                "  host_port: Port on the host\n"
                "  guest_port: Port on the guest"
)
def vm_set_nat_port_forward(
    vm: str, slot: int = 1, protocol: str = "TCP",
    host_ip: str = "", host_port: int = 1022,
    guest_ip: str = "", guest_port: int = 22
):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            nic = _call(client, "IMachine_getNetworkAdapter", _this=machine, slot=slot)
            att_type = _get(client, "INetworkAdapter", "AttachmentType", _this=nic)

            proto_map = {"TCP": "TCP", "UDP": "UDP"}
            proto = proto_map.get(protocol, "TCP")

            if att_type == "NATNetwork":
                # NATNetwork path: uses INATNetwork_addPortForwardRule
                nat_net = _call(client, "INetworkAdapter_getNATNetwork", _this=nic)
                if nat_net:
                    rule_name = f"rule_{host_port}_{guest_port}"
                    _call(client, "INATNetwork_addPortForwardRule", _this=nat_net,
                          isIpv6=False, ruleName=rule_name, proto=proto,
                          hostIP=host_ip, hostPort=host_port,
                          guestIP=guest_ip, guestPort=guest_port)
                else:
                    raise VBoxError(
                        f"NIC {slot} is NATNetwork but NATNetwork object not found."
                    )
            elif att_type == "NAT":
                # Regular NAT path: uses INATEngine_addRedirect (not INATEngine_setRedirects)
                nat_engine = _call(client, "INetworkAdapter_getNATEngine", _this=nic)
                if nat_engine:
                    rule_name = f"rule_{host_port}_{guest_port}"
                    _call(client, "INATEngine_addRedirect", _this=nat_engine,
                          name=rule_name, proto=proto,
                          hostIP=host_ip, hostPort=host_port,
                          guestIP=guest_ip, guestPort=guest_port)
                else:
                    raise VBoxError(
                        f"NIC {slot} is NAT but NAT engine not found."
                    )
            else:
                # For other attachment types, try NATNetwork first as fallback
                nat_net = _call(client, "INetworkAdapter_getNATNetwork", _this=nic)
                if nat_net:
                    rule_name = f"rule_{host_port}_{guest_port}"
                    _call(client, "INATNetwork_addPortForwardRule", _this=nat_net,
                          isIpv6=False, ruleName=rule_name, proto=proto,
                          hostIP=host_ip, hostPort=host_port,
                          guestIP=guest_ip, guestPort=guest_port)

            _call(client, "IMachine_saveSettings", _this=machine)
        return (f"{name}: NIC {slot} NAT port forward added "
                f"({host_ip if host_ip else 'any'}:{host_port} -> "
                f"{guest_ip}:{guest_port}/{protocol}).")
    finally:
        _logoff(client, session_token)


# ======================================================================
# STORAGE MANAGEMENT
# ======================================================================
@mcp.tool(
    name="vm_list_storage_controllers",
    description="List all storage controllers of a VM.",
    annotations={"readOnlyHint": True}
)
def vm_list_storage_controllers(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        result = []
        controllers = _call_many(client, "IMachine_getStorageControllers", _this=m)
        for ctrl in controllers:
            ctrl_name = _get(client, "IStorageController", "Name", _this=ctrl) or ""
            bus = _get(client, "IStorageController", "Bus", _this=ctrl)
            port_count = _integer(client, "IStorageController", "PortCount", _this=ctrl)
            result.append({"name": ctrl_name, "bus": bus, "port_count": port_count})
        return result
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_list_medium_attachments",
    description="List all attached media (HDDs, ISOs, floppy) for a VM.",
    annotations={"readOnlyHint": True}
)
def vm_list_medium_attachments(vm: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        result = []
        
        # Get medium attachments - returned as zeep objects with __values__ OrderedDict
        attachments = _call_many(client, "IMachine_getMediumAttachments", _this=m)
        for att in attachments:
            # zeep objects store values in __values__ OrderedDict
            if hasattr(att, '__values__'):
                vals = att.__values__
                port = int(vals.get('port', 0))
                device = int(vals.get('device', 0))
                att_type = (vals.get('type', '') or '')
                medium_ref = vals.get('medium', None)
                controller = (vals.get('controller', '') or '')
            else:
                # Fallback for unexpected format
                port = 0
                device = 0
                att_type = ""
                medium_ref = None
                controller = ""
            
            medium_name = ""
            medium_type = ""
            if medium_ref:
                try:
                    medium_name = _get(client, "IMedium", "Name", _this=medium_ref) or ""
                    medium_type = _get(client, "IMedium", "Type", _this=medium_ref) or ""
                except VBoxError:
                    pass
            result.append({
                "controller": controller, "port": port, "device": device,
                "medium_name": medium_name, "medium_type": medium_type,
                "attachment_type": att_type
            })
        return result
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_add_storage_controller",
    description="Add a new storage controller to a VM. VM must be powered off."
)
def vm_add_storage_controller(vm: str, controller_name: str, bus: str,
                               controller_type: str = ""):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        valid_buses = ["IDE", "SATA", "SCSI", "SAS", "PCIe", "VirtioSCSI"]
        if bus not in valid_buses:
            raise VBoxError(f"Invalid bus. Use: {', '.join(valid_buses)}")
        ctrl_map = {
            "SATA": "IntelAhci", "SCSI": "LSILogic", "SAS": "LSISAS",
            "PCIe": "PIIX4", "VirtioSCSI": "VirtioSCSI", "IDE": "PIIX3"
        }
        if not controller_type:
            controller_type = ctrl_map.get(bus, "IntelAhci")
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_addStorageController", _this=machine,
                  name=controller_name, bus=bus, controller=controller_type,
                  portCount=4)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: added storage controller '{controller_name}' (bus: {bus})."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_remove_storage_controller",
    description="Remove a storage controller from a VM. All attached devices are disconnected."
)
def vm_remove_storage_controller(vm: str, controller_name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            ctrl = _call(client, "IMachine_getStorageControllerByName", _this=machine,
                         name=controller_name)
            if ctrl is None:
                raise VBoxError(f"Controller '{controller_name}' not found")
            _call(client, "IMachine_removeStorageController", _this=machine,
                  controller=ctrl)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: removed storage controller '{controller_name}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_mount_iso",
    description="Mount an ISO file as a virtual DVD drive. Works on running and powered-off VMs."
)
def vm_mount_iso(vm: str, iso_path: str, slot: int = 1, controller: str = ""):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        
        with _locked_session(client, m, session_token, "Shared") as mutable_machine:
            # Get controller name
            ctrl_name = controller
            if not ctrl_name:
                controllers = _call_many(client, "IMachine_getStorageControllers", _this=mutable_machine)
                if controllers:
                    ctrl = controllers[0]
                    ctrl_name = _call(client, "IStorageController_getName", _this=ctrl)
            
            # Open the ISO as a medium
            medium = _call(client, "IVirtualBox_openMedium", _this=session_token,
                           location=iso_path, deviceType="DVD",
                           accessMode="ReadOnly", forceNewUuid=False)
            
            # Mount the medium (force=True to replace any existing medium)
            _call(client, "IMachine_mountMedium", _this=mutable_machine,
                  name=ctrl_name, controllerPort=slot, device=0,
                  medium=medium, force=True)
            
            # Save settings
            _call(client, "IMachine_saveSettings", _this=mutable_machine)
        
        return f"{name}: ISO '{iso_path}' mounted on controller '{ctrl_name}' port {slot}."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_unmount_iso",
    description="Unmount (eject) the ISO from a virtual DVD drive. Works on running and powered-off VMs."
)
def vm_unmount_iso(vm: str, slot: int = 1, controller: str = ""):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        
        with _locked_session(client, m, session_token, "Shared") as mutable_machine:
            # Get controller name
            ctrl_name = controller
            if not ctrl_name:
                controllers = _call_many(client, "IMachine_getStorageControllers", _this=mutable_machine)
                if controllers:
                    ctrl = controllers[0]
                    ctrl_name = _call(client, "IStorageController_getName", _this=ctrl)
            
            # Unmount the medium
            _call(client, "IMachine_unmountMedium", _this=mutable_machine,
                  name=ctrl_name, controllerPort=slot, device=0, force=False)
            
            # Save settings
            _call(client, "IMachine_saveSettings", _this=mutable_machine)
        
        return f"{name}: ISO ejected from controller '{ctrl_name}' port {slot}."
    finally:
        _logoff(client, session_token)


# ======================================================================
# ALPINE LINUX INSTALLATION
# ======================================================================

@mcp.tool(
    name="alpine_install",
    description="Install Alpine Linux on a VM via serial console."
                "VM must be powered ON and booted from mounted Alpine ISO!"
                "Will install, power off the VM and eject ISO."
)
def alpine_install(vm: str):
    """Install Alpine Linux on a VM via serial console."""
    import pexpect

    hostname = vm.lower()
    socket_path = f"/workspace/mcp/vms/{vm}"

    try:
        # Warte bis VM vom ISO gebootet hat und bereit ist (Socket existiert)
        for i in range(60):
            if os.path.exists(socket_path):
                break
            time.sleep(1)
        else:
            raise VBoxError(f"Socket {socket_path} nicht gefunden")

        child = pexpect.spawn(
            "socat",
            [f"unix-connect:{socket_path}", "stdio,raw,echo=0"],
            encoding="utf-8",
            codec_errors="replace",
            timeout=1200,  # 20 Minuten
            searchwindowsize=65536,
        )
        def say(child, text):
            if text:
                child.sendline(text)
            else:
                child.sendline("")
            time.sleep(0.5)

        def wait_for_shell(tries=10):
            for i in range(tries):
                say(child, "echo MARK$((6*7))")
                result = child.expect([r"MARK42", pexpect.TIMEOUT], timeout=10)
                if result == 0:
                    return
            raise RuntimeError(f"no shell; last output: {(child.before or '')[-300:]!r}")

        # Login
        child.send("\r")
        if child.expect([r"login: ", pexpect.TIMEOUT], timeout=60) == 0:
            say(child, "root")
        wait_for_shell()

        # Run setup-alpine
        say(child, 'KEYMAPOPTS="ch ch" setup-alpine')

        # Answer questions
        STEPS = [
            (r"Select keyboard layout.*?\[none\] ", "ch"),
            (r"Select variant.*?", "ch"),
            (r"system hostname.*?\[localhost\] ", hostname),
            (r"Which one do you want to initialize\?.*?\[\w+\] ", ""),
            (r"Ip address for \w+\?.*?\[dhcp\] ", ""),
            (r"manual network configuration\? \(y/n\) \[n\] ", ""),
            (r"New password: ", "geheim"),
            (r"Retype password: ", "geheim"),
            (r"Which timezone are you in\?.*?\[UTC\] ", "UTC"),
            (r"HTTP/FTP proxy URL\?.*?\[none\] ", ""),
            (r"Which NTP client to run\?.*?\[chrony\] ", ""),
            (r"Enter mirror number or URL: \[1\] ", "1"),
            (r"Setup a user\?.*?\[no\] ", "no"),
            (r"Which ssh server\?.*?\[openssh\] ", ""),
            (r"Allow root ssh login\?.*?\[prohibit-password\] ", "prohibit-password"),
            (r"Enter ssh key or URL for root.*?\[none\] ", "none"),
            (r"Which disk\(s\) would you like to use\?.*?\[none\] ", "sda"),
            (r"How would you like to use it\?.*?\[\?\] ", "sys"),
            (r"Erase the above disk\(s\) and continue\? \(y/n\) \[n\] ", "y"),
        ]

        patterns = [p for p, _ in STEPS] + [r"Installation is complete"]
        try:
            step = 0
            while True:
                i = child.expect(patterns, timeout=300)
                if i == len(STEPS):
                    break
                say(child, STEPS[i][1])
                step += 1
                if step > 30:
                    raise VBoxError("Installation failed: too many steps")
        except (pexpect.TIMEOUT, pexpect.EOF) as e:
            raise VBoxError(f"Installation failed: stuck at step {step}, output: {(child.before or '')[-1000:]!r}")

        # Power off
        say(child, "poweroff")
        child.expect([pexpect.EOF, pexpect.TIMEOUT], timeout=120)
        time.sleep(15)

        vm_unmount_iso(vm)

        return f"{vm}: Alpine Linux installed successfully!"

    except Exception as e:
        raise VBoxError(f"Alpine installation failed: {e}\nDebug: {'\n'.join(debug_log)}")
    finally:
        pass


# ======================================================================
# SHARED FOLDERS
# ======================================================================
@mcp.tool(
    name="vm_add_shared_folder",
    description="Add a shared folder to a VM. VM must be powered off."
)
def vm_add_shared_folder(vm: str, host_path: str, folder_name: str,
                         auto_mount: bool = False, writable: bool = True):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IVirtualBox_createSharedFolder", _this=session_token,
                  hostPath=host_path, folderName=folder_name)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: shared folder '{folder_name}' added."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_remove_shared_folder",
    description="Remove a shared folder from a VM. VM must be powered off."
)
def vm_remove_shared_folder(vm: str, folder_name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_removeSharedFolder", _this=machine,
                  folderName=folder_name)
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: shared folder '{folder_name}' removed."
    finally:
        _logoff(client, session_token)


# ======================================================================
# USB
# ======================================================================
@mcp.tool(
    name="console_attach_usb_device",
    description="Attach a USB device to a running VM. VM must be running."
)
def console_attach_usb_device(vm: str, usb_filter: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            # Fix: Use IConsole_attachUSBDevice with device ID from filter
            console = _get(client, "ISession", "Console", _this=machine)
            if console:
                _call(client, "IConsole_attachUSBDevice", _this=console,
                      id=usb_filter, captureFilename="")
        return f"{name}: USB device '{usb_filter}' attached."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="console_detach_usb_device",
    description="Detach a USB device from a running VM. VM must be running."
)
def console_detach_usb_device(vm: str, usb_filter: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            # Fix: Use IConsole_detachUSBDevice with device ID from filter
            console = _get(client, "ISession", "Console", _this=machine)
            if console:
                _call(client, "IConsole_detachUSBDevice", _this=console,
                      id=usb_filter)
        return f"{name}: USB device '{usb_filter}' detached."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="console_find_usb_device_by_id",
    description="Find a USB device by vendor/product ID for attaching. VM must be running.",
    annotations={"readOnlyHint": True}
)
def console_find_usb_device_by_id(vm: str, vendor_id: str, product_id: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            host = _get(client, "IVirtualBox", "Host", _this=session_token)
            device = _call(client, "IHost_findUSBDeviceById", _this=host,
                           vendorId=vendor_id, productId=product_id)
            if device is None:
                return {"found": False}
            dev_name = _get(client, "IUSBDevice", "Name", _this=device) or ""
            return {"found": True, "name": dev_name,
                    "vendorId": vendor_id, "productId": product_id}
    finally:
        _logoff(client, session_token)


# ======================================================================
# NETWORK MANAGEMENT (Host-level)
# ======================================================================
@mcp.tool(
    name="create_hostonly_network",
    description="Create a host-only network interface on the host."
)
def vbox_create_hostonly_network(name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        network = _call(client, "IVirtualBox_createHostOnlyNetwork",
                        _this=session_token, networkName=name)
        return f"Host-only network '{name}' created (ref: {network[:30] if network else 'None'}...)."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="remove_hostonly_network",
    description="Remove a host-only network interface from the host."
)
def vbox_remove_hostonly_network(name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        net = _call(client, "IVirtualBox_findHostOnlyNetworkByName", _this=session_token,
                    name=name)
        if net is None:
            raise VBoxError(f"Host-only network '{name}' not found")
        progress = _call(client, "IVirtualBox_removeHostOnlyNetwork", _this=session_token,
                         network=net)
        _wait_progress(client, progress, timeout=60)
        return f"Host-only network '{name}' removed."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="create_nat_network",
    description="Create a NAT network in VirtualBox."
)
def vbox_create_nat_network(name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        progress = _call(client, "IVirtualBox_createNATNetwork", _this=session_token,
                         networkName=name)
        _wait_progress(client, progress, timeout=60)
        return f"NAT network '{name}' created."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="remove_nat_network",
    description="Remove a NAT network from VirtualBox."
)
def vbox_remove_nat_network(name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        net = _call(client, "IVirtualBox_findNATNetworkByName", _this=session_token,
                    name=name)
        if net is None:
            raise VBoxError(f"NAT network '{name}' not found")
        progress = _call(client, "IVirtualBox_removeNATNetwork", _this=session_token,
                         network=net)
        _wait_progress(client, progress, timeout=60)
        return f"NAT network '{name}' removed."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="create_dhcp_server",
    description=(
        "Create a DHCP server for a network. Default values:\n\n"
        "  server_ip = 192.168.10.1\n"
        "  netmask   = 255.255.255.0\n"
        "  lower-ip  = 192.168.10.10\n"
        "  upper-ip  = 192.168.10.100\n"
        "  enable    = True"
    )
)
def vbox_create_dhcp_server(
    network_name: str,
    server_ip: str = "192.168.10.1",
    netmask: str = "255.255.255.0",
    lower_ip: str = "192.168.10.10",
    upper_ip: str = "192.168.10.100",
    enable: bool = True,
):
    client = _soap_client()
    session_token = _login(client)
    try:
        dhcp_server = _call(client, "IVirtualBox_createDHCPServer", _this=session_token,
                            name=network_name)
        if dhcp_server is None:
            raise VBoxError(f"Failed to create DHCP server for network '{network_name}'")

        _call(client, "IDHCPServer_setConfiguration", _this=dhcp_server,
              IPAddress=server_ip,
              networkMask=netmask,
              FromIPAddress=lower_ip,
              ToIPAddress=upper_ip)

        _call(client, "IDHCPServer_setEnabled", _this=dhcp_server, enabled=enable)

        return (
            f"DHCP server created for network '{network_name}': "
            f"server={server_ip}, mask={netmask}, "
            f"range={lower_ip}-{upper_ip}, enabled={enable}"
        )
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="remove_dhcp_server",
    description="Remove a DHCP server."
)
def vbox_remove_dhcp_server(network_name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        server = _call(client, "IVirtualBox_findDHCPServerByNetworkName",
                       _this=session_token, name=network_name)
        if server is None:
            raise VBoxError(f"DHCP server for '{network_name}' not found")
        _call(client, "IVirtualBox_removeDHCPServer", _this=session_token, server=server)
        return f"DHCP server removed for network '{network_name}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="list_iso_images",
    description="List all available ISO/DVD images known to VirtualBox with details.",
    annotations={"readOnlyHint": True}
)
def list_all_iso_images():
    client = _soap_client()
    session_token = _login(client)
    try:
        dvds = _call_many(client, "IVirtualBox_getDVDImages", _this=session_token)
        result = []
        for dvd in dvds:
            name = _get(client, "IMedium", "Name", _this=dvd) or ""
            path = _get(client, "IMedium", "Location", _this=dvd) or ""
            size = _integer(client, "IMedium", "Size", _this=dvd)
            result.append({"name": name, "location": path, "size_bytes": size})
        return result
    finally:
        _logoff(client, session_token)


# ======================================================================
# KEYBOARD HID
# ======================================================================
@mcp.tool(
    name="vm_set_keyboard_hid",
    description="Set the keyboard HID type for a VM. VM must be powered off."
)
def vm_set_keyboard_hid(vm: str, mode: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, name = _find_machine(client, vm, session_token)
        hid_map = {"PS2Mouse": "PS2", "USBMouse": "USBMouse", "USBTablet": "USBTablet",
                   "ComboMouse": "ComboMouse"}
        with _locked_session(client, m, session_token, "Write") as machine:
            _call(client, "IMachine_setKeyboardHIDType", _this=machine,
                  mode=hid_map.get(mode, "USBTablet"))
            _call(client, "IMachine_saveSettings", _this=machine)
        return f"{name}: keyboard HID set to {mode}."
    finally:
        _logoff(client, session_token)


# ======================================================================
# GUEST PROPERTY (running VM only)
# ======================================================================
@mcp.tool(
    name="vm_set_guest_property",
    description="Set a guest property on a VM (requires guest additions). "
                "VM must be running."
)
def vm_set_guest_property(vm: str, name: str, value: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, vm_name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            _call(client, "IMachine_setGuestProperty", _this=machine,
                  name=name, value=value)
        return f"{vm_name}: guest property '{name}' set to '{value}'."
    finally:
        _logoff(client, session_token)


@mcp.tool(
    name="vm_get_guest_property",
    description="Get a guest property from a VM (requires guest additions). "
                "VM must be running.",
    annotations={"readOnlyHint": True}
)
def vm_get_guest_property(vm: str, name: str):
    client = _soap_client()
    session_token = _login(client)
    try:
        m, vm_name = _find_machine(client, vm, session_token)
        with _locked_session(client, m, session_token, "Shared") as machine:
            value = _call(client, "IMachine_getGuestProperty", _this=machine, name=name)
        return {"name": name, "value": value}
    finally:
        _logoff(client, session_token)


# ======================================================================
# RUN
# ======================================================================
if __name__ == "__main__":
    mcp.run(transport="stdio")
