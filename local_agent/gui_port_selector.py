"""Module for detecting and selecting active llama.cpp server ports."""
from __future__ import annotations

import subprocess
import re
from pathlib import Path


__all__ = ['detect_llama_ports', 'get_preferred_port', 'is_port_active']


def detect_llama_ports() -> list[dict[str, str | int]]:
    """Find all running llama-server processes and return their ports.
    
    Returns list of dicts with 'port' and 'pid' keys for each active llama-server.
    Empty list if no servers found.
    """
    servers: list[dict[str, str | int]] = []
    
    try:
        result = subprocess.run(
            ['ps', 'aux'],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        
        if result.returncode != 0:
            return servers
        
        for line in result.stdout.split('\n'):
            if 'llama-server' in line and '--port' in line:
                # Extract port number
                port_match = re.search(r'--port\s+(\d+)', line)
                if not port_match:
                    continue
                
                port = port_match.group(1)
                
                # Extract PID
                parts = line.split()
                pid = parts[1] if len(parts) > 1 else 'unknown'
                
                servers.append({
                    'port': port,
                    'pid': pid,
                })
    except (subprocess.TimeoutExpired, PermissionError, OSError) as exc:
        pass
    
    return servers


def is_port_active(port: str) -> bool:
    """Check if a llama-server is active on the given port.
    
    Args:
        port: Port number as string (e.g., '49709')
        
    Returns:
        True if active server found on port, False otherwise.
    """
    try:
        result = subprocess.run(
            ['lsof', '-i', f':{port}', '-P', '-n'],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
        # Filter for llama processes in output
        for line in result.stdout.split('\n'):
            if 'llama' in line.lower():
                return True
        return False
    except Exception:
        return False


def get_preferred_port(available_ports: list[dict[str, str | int]] = None) -> str | None:
    """Get the preferred active llama-server port.
    
    Prioritizes port 49709 (most common), then any other active port.
    Returns None if no active server found.
    
    Args:
        available_ports: Optional list of known ports. If None, detected fresh.
        
    Returns:
        Port number as string (e.g., '49709') or None if no server active.
    """
    # Check known preferred ports first
    for preferred in ['49709', '11434', '11435']:
        if available_ports:
            for s in available_ports:
                if s.get('port') == preferred and is_port_active(preferred):
                    return preferred
        else:
            if is_port_active(preferred):
                return preferred
    
    # Fall back to detected ports
    if not available_ports:
        available_ports = detect_llama_ports()
    
    if available_ports:
        # Return first active port (usually the most recent one)
        for server in available_ports:
            port = server.get('port')
            if port and is_port_active(port):
                return port
    
    return None