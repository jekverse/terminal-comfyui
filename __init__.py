"""
Bottom Panel Terminal Extension for ComfyUI
A standalone terminal extension that appears in the bottom panel.
Works on Linux including containers (Docker, RunPod, etc.)
"""

import os
import subprocess
import threading
import time
import signal
import pty
import select
import fcntl
import termios
import struct
import shutil
from aiohttp import web
from server import PromptServer

WEB_DIRECTORY = "./web/js"
NODE_CLASS_MAPPINGS = {}
__all__ = ["WEB_DIRECTORY"]

# Global state
current_working_directory = os.getcwd()
current_process = None
current_master_fd = None
process_lock = threading.Lock()
shell_starting = False

def find_shell():
    """Find available shell."""
    for shell in ["/bin/bash", "/bin/sh", "/usr/bin/bash", "/usr/bin/sh"]:
        if os.path.exists(shell):
            return shell
    for name in ["bash", "sh", "ash", "dash"]:
        path = shutil.which(name)
        if path:
            return path
    return None

def output_reader(master_fd):
    """Reads output from the PTY master fd and sends it to the frontend."""
    global current_master_fd
    try:
        while current_master_fd == master_fd:
            try:
                r, w, x = select.select([master_fd], [], [], 0.05)
                if master_fd in r:
                    data = os.read(master_fd, 4096)
                    if not data:
                        break
                    text = data.decode('utf-8', errors='replace')
                    try:
                        PromptServer.instance.send_sync("comfy.terminal.output", {
                            "text": text,
                            "type": "stdout"
                        })
                    except:
                        pass
            except (OSError, ValueError):
                break
    except Exception as e:
        print(f"[BottomPanelTerminal] Output reader error: {e}")

def monitor_process(proc, master_fd):
    """Waits for process to finish and cleans up."""
    global current_process, current_master_fd
    try:
        proc.wait()
    except:
        pass
    
    with process_lock:
        if current_process == proc:
            current_process = None
            if current_master_fd == master_fd:
                try:
                    os.close(master_fd)
                except:
                    pass
                current_master_fd = None
    
    try:
        PromptServer.instance.send_sync("comfy.terminal.status", {"running": False})
    except:
        pass

def start_shell():
    """Starts a persistent shell if not already running."""
    global current_process, current_master_fd, current_working_directory, shell_starting
    
    if shell_starting:
        return False
        
    with process_lock:
        if current_process and current_process.poll() is None:
            return True
        
        shell_starting = True

    shell = find_shell()
    if not shell:
        shell_starting = False
        return False

    try:
        master_fd, slave_fd = pty.openpty()
        
        # Set initial terminal size
        try:
            fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        except:
            pass
        
        # Environment for container compatibility
        env = os.environ.copy()
        env['TERM'] = 'xterm-256color'
        env['SHELL'] = shell
        env['PS1'] = '\\[\\033[32m\\]\\u@\\h\\[\\033[0m\\]:\\[\\033[34m\\]\\w\\[\\033[0m\\]\\$ '
        
        process = subprocess.Popen(
            [shell],
            cwd=current_working_directory,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            preexec_fn=os.setsid,
            close_fds=True
        )
        
        os.close(slave_fd)
        
        with process_lock:
            current_process = process
            current_master_fd = master_fd

        # Start reader thread with low priority
        reader_thread = threading.Thread(target=output_reader, args=(master_fd,), daemon=True)
        reader_thread.start()
        
        monitor_thread = threading.Thread(target=monitor_process, args=(process, master_fd), daemon=True)
        monitor_thread.start()

        print(f"[BottomPanelTerminal] Shell started: {shell} (PID: {process.pid})")
        shell_starting = False
        return True
        
    except Exception as e:
        print(f"[BottomPanelTerminal] Failed to start shell: {e}")
        shell_starting = False
        return False

@PromptServer.instance.routes.post("/terminal/execute")
async def execute_command(request):
    global current_process, current_master_fd
    
    try:
        data = await request.json()
        command = data.get("command", "")

        # Start shell if not running
        if not current_process or current_process.poll() is not None:
            # Start shell in background thread to not block
            def start_in_bg():
                if start_shell():
                    # Send initial newline after shell ready
                    time.sleep(0.3)
                    with process_lock:
                        if current_master_fd:
                            try:
                                os.write(current_master_fd, b'\n')
                            except:
                                pass
            
            threading.Thread(target=start_in_bg, daemon=True).start()
            return web.json_response({"status": "starting"})

        # Write command to PTY
        with process_lock:
            if current_master_fd:
                try:
                    if command:
                        os.write(current_master_fd, command.encode('utf-8'))
                    return web.json_response({"status": "input_sent"})
                except Exception as e:
                    return web.json_response({"error": f"Write failed: {e}"}, status=500)
        
        return web.json_response({"error": "No terminal session"}, status=500)

    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

@PromptServer.instance.routes.post("/terminal/interrupt")
async def interrupt_process(request):
    global current_process
    with process_lock:
        if current_process and current_process.poll() is None:
            try:
                os.killpg(os.getpgid(current_process.pid), signal.SIGINT)
                return web.json_response({"status": "interrupted"})
            except Exception as e:
                return web.json_response({"error": str(e)}, status=500)
    return web.json_response({"error": "No running process"}, status=400)

@PromptServer.instance.routes.post("/terminal/resize")
async def resize_terminal(request):
    global current_master_fd
    try:
        data = await request.json()
        cols = data.get("cols", 80)
        rows = data.get("rows", 24)
        
        with process_lock:
            if current_master_fd:
                fcntl.ioctl(current_master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                return web.json_response({"status": "resized"})
        return web.json_response({"error": "No terminal session"}, status=400)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

print("[BottomPanelTerminal] Extension loaded")
