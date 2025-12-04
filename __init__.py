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

def find_shell():
    """Find available shell."""
    # Check common paths first
    for shell in ["/bin/bash", "/bin/sh", "/usr/bin/bash", "/usr/bin/sh"]:
        if os.path.exists(shell):
            return shell
    # Fallback to PATH search
    for name in ["bash", "sh", "ash", "dash"]:
        path = shutil.which(name)
        if path:
            return path
    return None

def output_reader(master_fd):
    """Reads output from the PTY master fd and sends it to the frontend."""
    global current_master_fd
    try:
        while True:
            if master_fd != current_master_fd:
                break
            r, w, x = select.select([master_fd], [], [], 0.1)
            if master_fd in r:
                try:
                    data = os.read(master_fd, 4096)
                    if not data:
                        break
                    text = data.decode('utf-8', errors='replace')
                    PromptServer.instance.send_sync("comfy.terminal.output", {
                        "text": text,
                        "type": "stdout"
                    })
                except OSError:
                    break
    except Exception as e:
        print(f"[BottomPanelTerminal] Output reader error: {e}")

def monitor_process(proc, master_fd):
    """Waits for process to finish and cleans up."""
    global current_process, current_master_fd
    proc.wait()
    time.sleep(0.1)
    
    with process_lock:
        if current_process == proc:
            current_process = None
            if current_master_fd:
                try:
                    os.close(current_master_fd)
                except:
                    pass
                current_master_fd = None
    PromptServer.instance.send_sync("comfy.terminal.status", {"running": False})

def start_shell():
    """Starts a persistent shell if not already running."""
    global current_process, current_master_fd, current_working_directory
    
    with process_lock:
        if current_process and current_process.poll() is None:
            return True

        shell = find_shell()
        if not shell:
            PromptServer.instance.send_sync("comfy.terminal.output", {
                "text": "\x1b[31mError: No shell found!\x1b[0m\r\n",
                "type": "stderr"
            })
            return False

        try:
            master_fd, slave_fd = pty.openpty()
            
            # Set terminal size before starting
            fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            
            # Environment for container compatibility
            env = os.environ.copy()
            env['TERM'] = 'xterm-256color'
            env['SHELL'] = shell
            # Force a visible prompt for containers without .bashrc
            env['PS1'] = '\\[\\033[01;32m\\]\\u@\\h\\[\\033[00m\\]:\\[\\033[01;34m\\]\\w\\[\\033[00m\\]\\$ '
            
            # Use login shell for proper initialization
            # -l = login shell (reads profile), -i = interactive
            shell_args = [shell]
            if "bash" in shell:
                shell_args = [shell, "--login", "-i"]
            else:
                shell_args = [shell, "-l", "-i"]
            
            process = subprocess.Popen(
                shell_args,
                cwd=current_working_directory,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=env,
                preexec_fn=os.setsid,
                close_fds=True
            )
            
            os.close(slave_fd)
            
            current_process = process
            current_master_fd = master_fd

            threading.Thread(target=output_reader, args=(master_fd,), daemon=True).start()
            threading.Thread(target=monitor_process, args=(process, master_fd), daemon=True).start()
            
            # Give shell time to start, then send a newline to trigger prompt
            time.sleep(0.2)
            try:
                os.write(master_fd, b'\n')
            except:
                pass

            PromptServer.instance.send_sync("comfy.terminal.status", {"running": True})
            print(f"[BottomPanelTerminal] Shell started: {shell} (PID: {process.pid})")
            return True
        except Exception as e:
            print(f"[BottomPanelTerminal] Failed to start shell: {e}")
            PromptServer.instance.send_sync("comfy.terminal.output", {
                "text": f"\x1b[31mError starting shell: {e}\x1b[0m\r\n",
                "type": "stderr"
            })
            return False

@PromptServer.instance.routes.post("/terminal/execute")
async def execute_command(request):
    global current_process, current_master_fd
    
    try:
        data = await request.json()
        command = data.get("command")
        
        if command is None:
            return web.json_response({"error": "No command provided"}, status=400)

        if not current_process or current_process.poll() is not None:
            if not start_shell():
                return web.json_response({"error": "Failed to start shell"}, status=500)

        with process_lock:
            if current_master_fd:
                try:
                    os.write(current_master_fd, command.encode('utf-8'))
                    return web.json_response({"status": "input_sent"})
                except Exception as e:
                    return web.json_response({"error": f"Failed to write: {str(e)}"}, status=500)
            else:
                return web.json_response({"error": "No terminal session"}, status=500)

    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

@PromptServer.instance.routes.post("/terminal/interrupt")
async def interrupt_process(request):
    global current_process
    with process_lock:
        if current_process and current_process.poll() is None:
            try:
                if hasattr(os, "killpg"):
                    os.killpg(os.getpgid(current_process.pid), signal.SIGINT)
                else:
                    current_process.send_signal(signal.SIGINT)
                return web.json_response({"status": "interrupted"})
            except Exception as e:
                return web.json_response({"error": str(e)}, status=500)
        else:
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
                try:
                    fcntl.ioctl(current_master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                    return web.json_response({"status": "resized"})
                except Exception as e:
                    return web.json_response({"error": f"Failed to resize: {str(e)}"}, status=500)
            else:
                return web.json_response({"error": "No terminal session"}, status=400)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

print("[BottomPanelTerminal] Extension loaded")
