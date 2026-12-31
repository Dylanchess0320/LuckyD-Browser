/**
 * LuckyD Code — VSCode Extension
 *
 * Wraps the Python coding agent as a VS Code chat panel.
 * DeepSeek-powered agentic coding with multi-agent swarms, LSP, and autonomous tool execution.
 */

const vscode = require('vscode');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');

// ─── State ──────────────────────────────────────────────────────────

let chatPanel = null;
let agentProcess = null;
let thinking = false;
let currentModel = 'auto';

// ─── Activation ─────────────────────────────────────────────────────

function activate(context) {
    console.log('LuckyD Code Agent activated');

    context.subscriptions.push(
        vscode.commands.registerCommand('luckyd-code.openChat', openChat),
        vscode.commands.registerCommand('luckyd-code.fixThis', fixThis),
        vscode.commands.registerCommand('luckyd-code.explainThis', explainThis),
        vscode.commands.registerCommand('luckyd-code.generateTests', generateTests),
        vscode.commands.registerCommand('luckyd-code.runTestsForFile', runTestsForFile),
        vscode.commands.registerCommand('luckyd-code.revertLastEdit', revertLastEdit)
    );

    const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
    statusBar.text = '$(hubot) LuckyD';
    statusBar.tooltip = 'LuckyD Code Agent — Click to chat';
    statusBar.command = 'luckyd-code.openChat';
    statusBar.show();
    context.subscriptions.push(statusBar);
}

// ─── Chat Panel ─────────────────────────────────────────────────────

function openChat() {
    if (chatPanel) {
        chatPanel.reveal(vscode.ViewColumn.Two);
        return;
    }

    chatPanel = vscode.window.createWebviewPanel(
        'luckydCodeChat',
        'LuckyD Code Agent',
        vscode.ViewColumn.Two,
        {
            enableScripts: true,
            retainContextWhenHidden: true,
            localResourceRoots: []
        }
    );

    chatPanel.webview.html = getWebviewContent();
    chatPanel.onDidDispose(() => { chatPanel = null; killAgent(); });

    // Handle messages FROM webview (supports the chat.html protocol + legacy names)
    chatPanel.webview.onDidReceiveMessage(async (msg) => {
        switch (msg.type) {
            case 'query':
            case 'sendPrompt':
                await handleUserMessage(msg.text, msg.thinking, msg.model);
                break;
            case 'cancel':
            case 'stop':
                killAgent();
                chatPanel.webview.postMessage({ type: 'setWaiting', value: false });
                break;
            case 'set_mode':
                thinking = msg.thinking;
                break;
            case 'set_model':
                currentModel = msg.model;
                break;
            case 'clear':
                killAgent();
                break;
        }
    });

    // Initial context
    sendContext();
}

// ─── Message Handling ───────────────────────────────────────────────

async function handleUserMessage(userText, useThinking, modelOverride) {
    if (!chatPanel) return;

    const config = vscode.workspace.getConfiguration('luckyd-code');
    const pythonCmd = config.get('pythonCommand', 'python');
    const agentPath = config.get('agentPath') || getDefaultAgentPath();
    const model = modelOverride || currentModel || config.get('model', 'auto');
    const useThink = useThinking !== undefined ? useThinking : thinking;

    const fullPrompt = await buildPrompt(userText);

    // Spawn the agent in JSON-line mode (--json): one event object per line.
    const args = ['--json'];
    if (model && model !== 'auto') args.push('--model', model);
    if (useThink) args.push('--thinking');

    killAgent();

    let streamedContent = '';
    let finalResult = '';
    let sawError = false;
    let finished = false;
    const post = (m) => { if (chatPanel) chatPanel.webview.postMessage(m); };
    const finish = () => {
        if (finished) return;
        finished = true;
        post({ type: 'setWaiting', value: false });
        post({ type: 'focus' });
    };

    try {
        post({ type: 'setWaiting', value: true });
        agentProcess = spawn(pythonCmd, ['main.py', ...args], {
            cwd: agentPath,
            env: { ...process.env, PYTHONUNBUFFERED: '1', TERM: 'dumb' },
            stdio: ['pipe', 'pipe', 'pipe']
        });

        if (agentProcess.stdin) {
            agentProcess.stdin.on('error', () => { /* child exited before reading */ });
            agentProcess.stdin.end(fullPrompt + '\n');
        }

        let buffer = '';
        const handleLine = (line) => {
            const trimmed = line.trim();
            if (!trimmed) return;
            let parsed = null;
            try { parsed = JSON.parse(trimmed); } catch (e) { parsed = null; }
            if (!parsed || typeof parsed !== 'object') {
                console.log('[LuckyD Agent]', trimmed);
                return;
            }
            switch (parsed.type) {
                case 'token': {
                    const text = parsed.text || '';
                    if (text) {
                        streamedContent += text;
                        post({ type: 'addChunk', text });
                    }
                    break;
                }
                case 'thinking':
                    // Reasoning traces are not shown in the panel answer.
                    break;
                case 'tool_call':
                    post({ type: 'status', text: 'Running ' + (parsed.name || 'tool') + '…' });
                    break;
                case 'tool_result':
                    post({ type: 'addToolResult', text: parsed.text || '' });
                    break;
                case 'result':
                    finalResult = parsed.text || '';
                    break;
                case 'error':
                    sawError = true;
                    post({ type: 'error', text: parsed.text || 'Agent error' });
                    break;
                case 'done':
                    break;
                default:
                    break;
            }
        };
        agentProcess.stdout.on('data', (data) => {
            buffer += data.toString();
            let idx;
            while ((idx = buffer.indexOf('\n')) >= 0) {
                const line = buffer.slice(0, idx);
                buffer = buffer.slice(idx + 1);
                handleLine(line);
            }
        });
        agentProcess.stdout.on('end', () => {
            if (buffer) { handleLine(buffer); buffer = ''; }
        });

        agentProcess.stderr.on('data', (data) => {
            console.error('[LuckyD Agent]', data.toString());
        });

        agentProcess.on('close', (code) => {
            if (!streamedContent && finalResult && !sawError) {
                post({ type: 'addMessage', sender: 'agent', text: finalResult });
            } else if (!streamedContent && !finalResult && !sawError && code) {
                post({ type: 'error', text: 'Agent exited with code ' + code + '.' });
            }
            finish();
            agentProcess = null;
        });

        agentProcess.on('error', (err) => {
            post({
                type: 'error',
                text: 'Failed to start agent: ' + err.message +
                    '\n\nMake sure Python is installed and the agent path is set correctly.' +
                    '\nExpected path: ' + agentPath
            });
            finish();
            agentProcess = null;
        });

    } catch (err) {
        post({ type: 'error', text: 'Error: ' + err.message });
        finish();
    }
}

// ─── Quick Commands ─────────────────────────────────────────────────

async function fixThis() {
    const editor = vscode.window.activeTextEditor;
    if (!editor) return vscode.window.showWarningMessage('No active editor');

    const selection = editor.selection;
    const text = selection.isEmpty
        ? editor.document.getText()
        : editor.document.getText(selection);

    const range = selection.isEmpty
        ? new vscode.Range(0, 0, editor.document.lineCount - 1, 0)
        : selection;

    openChat();
    await handleUserMessage(
        'Fix the following code. Apply fixes directly to the file.\n\n' +
        'File: ' + editor.document.fileName + '\n' +
        'Lines: ' + (range.start.line + 1) + '-' + (range.end.line + 1) +
        '\n\n```\n' + text + '\n```'
    );
}

async function explainThis() {
    const editor = vscode.window.activeTextEditor;
    if (!editor) return vscode.window.showWarningMessage('No active editor');

    const selection = editor.selection;
    const text = selection.isEmpty
        ? editor.document.getText()
        : editor.document.getText(selection);

    openChat();
    await handleUserMessage('Explain this code:\n\n```\n' + text + '\n```');
}

async function runTestsForFile() {
    const editor = vscode.window.activeTextEditor;
    if (!editor) return vscode.window.showWarningMessage('No active editor');

    const fileName = editor.document.fileName;
    openChat();
    await handleUserMessage(
        'Run the tests affected by the current file and report the result.\n' +
        'File: ' + fileName + '\n' +
        'Use the verify loop / affected-test discovery (tests/test_* next to the ' +
        'file), run them, and tell me pass/fail counts. If a test fails because ' +
        'of a recent edit, explain why before changing anything.'
    );
}

async function revertLastEdit() {
    // Real checkpoint revert (not a prompt): spawn the agent's own
    // CheckpointManager in the agent checkout and undo the last recorded
    // edit. Reports exactly which file was restored (or that the
    // checkpoint file was removed for a create).
    const config = vscode.workspace.getConfiguration('luckyd-code');
    const pythonCmd = config.get('pythonCommand', 'python');
    const agentPath = config.get('agentPath') || getDefaultAgentPath();
    const script = [
        'import json',
        'from core.checkpoint import get_checkpoint_manager',
        'diff = get_checkpoint_manager().undo_last()',
        'if diff is None:',
        '    print(json.dumps({"restored": False}))',
        'else:',
        '    print(json.dumps({"restored": True, "file": diff.file_path,',
        '                      "additions": diff.additions, "deletions": diff.deletions,',
        '                      "diff": diff.diff_text[:4000]}))',
    ].join('\n');

    await new Promise((resolve) => {
        const child = spawn(pythonCmd, ['-c', script], { cwd: agentPath });
        let out = '';
        let err = '';
        child.stdout.on('data', (d) => { out += d.toString(); });
        child.stderr.on('data', (d) => { err += d.toString(); });
        child.on('error', (e) => {
            vscode.window.showErrorMessage('LuckyD revert failed to start: ' + e.message);
            resolve();
        });
        child.on('close', () => {
            try {
                const parsed = JSON.parse(out.trim().split('\n').pop());
                if (parsed.restored) {
                    vscode.window.showInformationMessage(
                        'LuckyD reverted: ' + parsed.file +
                        ' (+' + parsed.additions + '/-' + parsed.deletions + ')');
                    if (chatPanel) {
                        chatPanel.webview.postMessage({
                            type: 'addToolResult',
                            text: 'Reverted last edit: ' + parsed.file + '\n' + (parsed.diff || ''),
                        });
                    }
                } else {
                    vscode.window.showWarningMessage('LuckyD: nothing to undo (no checkpoint).');
                }
            } catch (e) {
                vscode.window.showErrorMessage(
                    'LuckyD revert failed: ' + (err.trim().split('\n').pop() || out.trim() || e.message));
            }
            resolve();
        });
    });
}

async function generateTests() {
    const editor = vscode.window.activeTextEditor;
    if (!editor) return vscode.window.showWarningMessage('No active editor');

    const text = editor.document.getText();
    const fileName = path.basename(editor.document.fileName);

    openChat();
    await handleUserMessage(
        'Generate comprehensive tests for this file. Write them to a new file named ' +
        '"test_' + fileName + '" in the appropriate test directory.\n\n' +
        'File: ' + editor.document.fileName + '\n\n```\n' + text + '\n```'
    );
}

// ─── Context ────────────────────────────────────────────────────────

async function sendContext() {
    const editor = vscode.window.activeTextEditor;
    if (editor) {
        const doc = editor.document;
        const sel = editor.selection;
        let text = path.basename(doc.fileName) + ' (' + doc.languageId + ')';
        if (!sel.isEmpty) {
            text += ' [L' + (sel.start.line + 1) + '-' + (sel.end.line + 1) + ']';
        }
        chatPanel.webview.postMessage({ type: 'context', text });
    } else {
        chatPanel.webview.postMessage({ type: 'context', text: '' });
    }
}

vscode.window.onDidChangeActiveTextEditor(() => sendContext());
vscode.window.onDidChangeTextEditorSelection(() => sendContext());

async function refreshContext() {
    const editor = vscode.window.activeTextEditor;
    const ctx = {
        activeFile: null,
        selection: null,
        diagnostics: [],
        workspaceFolder: null
    };

    if (!vscode.workspace.workspaceFolders || !vscode.workspace.workspaceFolders.length) return ctx;

    const root = vscode.workspace.workspaceFolders[0].uri.fsPath;
    ctx.workspaceFolder = root;

    if (editor) {
        const doc = editor.document;
        const sel = editor.selection;
        ctx.activeFile = {
            path: doc.fileName,
            relative: path.relative(root, doc.fileName),
            language: doc.languageId,
            lineCount: doc.lineCount
        };
        if (!sel.isEmpty) {
            ctx.selection = {
                start: { line: sel.start.line + 1, col: sel.start.character },
                end: { line: sel.end.line + 1, col: sel.end.character },
                text: doc.getText(sel)
            };
        }
        const diags = vscode.languages.getDiagnostics(doc.uri);
        ctx.diagnostics = diags.slice(0, 10).map(d => ({
            line: d.range.start.line + 1,
            col: d.range.start.character,
            severity: ['error', 'warning', 'info', 'hint'][d.severity] || 'unknown',
            message: d.message
        }));
    }
    return ctx;
}

async function buildPrompt(userText) {
    const ctx = await refreshContext();
    let prompt = '';

    if (ctx.workspaceFolder) {
        prompt += '# Workspace: ' + ctx.workspaceFolder + '\n\n';
    }
    if (ctx.activeFile) {
        prompt += '# Current file: ' + ctx.activeFile.relative + '\n';
        prompt += '# Language: ' + ctx.activeFile.language + '\n\n';
    }
    if (ctx.selection) {
        prompt += '# Selected code (lines ' + ctx.selection.start.line + '-' + ctx.selection.end.line + '):\n';
        prompt += '```\n' + ctx.selection.text + '\n```\n\n';
    }
    if (ctx.diagnostics.length) {
        prompt += '# Current errors/warnings:\n';
        for (const d of ctx.diagnostics) {
            prompt += '#  [' + d.severity + '] Line ' + d.line + ': ' + d.message + '\n';
        }
        prompt += '\n';
    }

    prompt += userText;
    return prompt;
}

// ─── Helpers ────────────────────────────────────────────────────────

function getDefaultAgentPath() {
    const candidates = [
        path.join(require('os').homedir(), 'OneDrive', 'Desktop', 'coding-agent'),
        path.join(require('os').homedir(), 'coding-agent'),
    ];
    for (const p of candidates) {
        if (fs.existsSync(path.join(p, 'main.py'))) return p;
    }
    return candidates[0];
}

function killAgent() {
    if (agentProcess) {
        try { agentProcess.kill('SIGTERM'); } catch (e) { /* ignore */ }
        agentProcess = null;
    }
}

// ─── Webview HTML ───────────────────────────────────────────────────

function getWebviewContent() {
    const htmlPath = path.join(__dirname, 'media', 'chat.html');
    try {
        return fs.readFileSync(htmlPath, 'utf8');
    } catch (e) {
        return '<!DOCTYPE html><html><body style="font-family:sans-serif;padding:20px;background:#1e1e1e;color:#d4d4d4;"><h2>LuckyD Code</h2><p>Chat UI not found at: ' + htmlPath + '</p></body></html>';
    }
}

module.exports = { activate, deactivate: function() { killAgent(); } };
