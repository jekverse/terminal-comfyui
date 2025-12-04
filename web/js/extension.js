import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

// Load xterm.js and addon-fit from CDN
const loadScript = (src) => {
    return new Promise((resolve, reject) => {
        // Check if already loaded
        if (document.querySelector(`script[src="${src}"]`)) {
            resolve();
            return;
        }
        const script = document.createElement("script");
        script.src = src;
        script.onload = resolve;
        script.onerror = reject;
        document.head.appendChild(script);
    });
};

const loadCSS = (href) => {
    if (document.querySelector(`link[href="${href}"]`)) return;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    document.head.appendChild(link);
};

// Terminal state for bottom panel
const terminalState = {
    term: null,
    fitAddon: null,
    isInitialized: false
};

app.registerExtension({
    name: "Comfy.BottomPanelTerminal",
    
    async setup() {
        console.log("Bottom Panel Terminal Extension loaded");
        
        // Load xterm resources
        loadCSS("https://cdn.jsdelivr.net/npm/xterm@5.3.0/css/xterm.css");
        await loadScript("https://cdn.jsdelivr.net/npm/xterm@5.3.0/lib/xterm.js");
        await loadScript("https://cdn.jsdelivr.net/npm/xterm-addon-fit@0.8.0/lib/xterm-addon-fit.js");

        // Listen for WebSocket events
        api.addEventListener("comfy.terminal.output", (event) => {
            const { text } = event.detail;
            if (terminalState.term) {
                terminalState.term.write(text);
            }
        });
    },
    
    // Register bottom panel tab
    bottomPanelTabs: [
        {
            id: 'bottom-panel-terminal',
            title: 'Terminal',
            targetPanel: 'terminal',
            type: 'custom',
            render: (el) => {
                el.innerHTML = '';
                el.style.display = 'flex';
                el.style.flexDirection = 'column';
                el.style.height = '100%';
                el.style.backgroundColor = '#000';
                el.style.padding = '0';
                el.style.overflow = 'hidden';
                
                // Terminal container
                const termContainer = document.createElement('div');
                termContainer.style.flex = '1';
                termContainer.style.width = '100%';
                termContainer.style.height = '100%';
                el.appendChild(termContainer);
                
                // Initialize xterm if not already
                if (!terminalState.term) {
                    terminalState.term = new Terminal({
                        cursorBlink: true,
                        fontSize: 14,
                        fontFamily: 'Menlo, Monaco, "Courier New", monospace',
                        theme: {
                            background: '#000000',
                        },
                        scrollback: 5000
                    });
                    
                    const FitAddon = window.FitAddon.FitAddon;
                    terminalState.fitAddon = new FitAddon();
                    terminalState.term.loadAddon(terminalState.fitAddon);
                    
                    // Handle input
                    terminalState.term.onData(async (data) => {
                        try {
                            await api.fetchApi("/terminal/execute", {
                                method: "POST",
                                body: JSON.stringify({ command: data }),
                            });
                        } catch (e) {
                            console.error("Terminal input error:", e);
                        }
                    });
                }
                
                // Open terminal in container
                terminalState.term.open(termContainer);
                
                // Fit terminal to container
                setTimeout(() => {
                    if (terminalState.fitAddon) {
                        terminalState.fitAddon.fit();
                        const cols = terminalState.term.cols;
                        const rows = terminalState.term.rows;
                        api.fetchApi("/terminal/resize", {
                            method: "POST",
                            body: JSON.stringify({ cols, rows }),
                        });
                    }
                }, 100);
                
                // Handle resize
                const resizeObserver = new ResizeObserver(() => {
                    if (terminalState.fitAddon && terminalState.term) {
                        terminalState.fitAddon.fit();
                        const cols = terminalState.term.cols;
                        const rows = terminalState.term.rows;
                        api.fetchApi("/terminal/resize", {
                            method: "POST",
                            body: JSON.stringify({ cols, rows }),
                        });
                    }
                });
                resizeObserver.observe(termContainer);
                
                // Start terminal session
                startTerminalSession();
            }
        }
    ]
});

async function startTerminalSession() {
    try {
        await api.fetchApi("/terminal/execute", {
            method: "POST",
            body: JSON.stringify({ command: "" }),
        });
    } catch (e) {
        console.error("Failed to start terminal session", e);
    }
}
