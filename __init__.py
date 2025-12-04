"""
Bottom Panel Terminal Extension for ComfyUI
A standalone terminal extension that appears in the bottom panel.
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
                    data = os.read(master_fd, 1024)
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
        print(f"Terminal output reader error: {e}")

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

        try:
            master_fd, slave_fd = pty.openpty()
            shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
            
            process = subprocess.Popen(
                [shell],
                cwd=current_working_directory,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                preexec_fn=os.setsid,
                close_fds=True 
            )
            
            os.close(slave_fd)
            
            current_process = process
            current_master_fd = master_fd

            threading.Thread(target=output_reader, args=(master_fd,), daemon=True).start()
            threading.Thread(target=monitor_process, args=(process, master_fd), daemon=True).start()

            PromptServer.instance.send_sync("comfy.terminal.status", {"running": True})
            return True
        except Exception as e:
            print(f"Failed to start shell: {e}")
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
            start_shell()

        with process_lock:
            if current_master_fd:
                try:
                    os.write(current_master_fd, command.encode('utf-8'))
                    return web.json_response({"status": "input_sent"})
                except Exception as e:
                    return web.json_response({"error": f"Failed to write to pty: {str(e)}"}, status=500)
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
                    return web.json_response({"error": f"Failed to resize pty: {str(e)}"}, status=500)
            else:
                return web.json_response({"error": "No terminal session"}, status=400)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)
