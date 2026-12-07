const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');

function makeClient(fetchImpl = fetch) {
    const scope = vm.createContext({ fetch: fetchImpl, TextDecoder });
    vm.runInContext(readFileSync('static/mcp-client.js', 'utf8'), scope);
    const Client = vm.runInContext('MCPStreamableHTTPClient', scope);
    return new Client(process.env.MCP_TEST_URL || 'http://localhost/mcp/');
}

function streamed(text, { bytewise = false, cancel = () => {}, keepOpen = false } = {}) {
    const bytes = new TextEncoder().encode(text);
    const pieces = bytewise ? Array.from(bytes, byte => Uint8Array.of(byte)) : [bytes];
    return new Response(new ReadableStream({
        pull(controller) {
            if (pieces.length) controller.enqueue(pieces.shift());
            else if (!keepOpen) controller.close();
        },
        cancel
    }), { headers: { 'Content-Type': 'text/event-stream' } });
}

test('UTF-8、CRLF、多行 data、心跳和多个事件可跨任意分片', async () => {
    const message = { jsonrpc: '2.0', id: 1, result: { answer: '你好🌍\n"quoted"' } };
    const json = JSON.stringify(message);
    const split = json.indexOf('"result"');
    const wire = ': heartbeat\r\nevent: message\r\ndata: ' + json.slice(0, split) +
        '\r\ndata: ' + json.slice(split) + '\r\n\r\n';
    const client = makeClient();
    const messages = [];
    for await (const result of client.readMessages(streamed(wire, { bytewise: true }))) {
        messages.push(JSON.parse(JSON.stringify(result)));
    }
    assert.deepEqual(messages, [message]);
});

test('最终结果后取消读取并释放连接', async () => {
    let canceled = false;
    const client = makeClient(async () => streamed(
        'data: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n',
        { bytewise: true, keepOpen: true, cancel: () => { canceled = true; } }
    ));
    const result = await client.request('tools/list');
    assert.equal(result.ok, true);
    assert.equal(canceled, true);
});

test('传输中断、错误事件、非法 JSON 和 HTTP 错误不会被当作成功', async () => {
    for (const [wire, expected] of [
        ['', /未收到最终结果/],
        ['data: {"jsonrpc":"2.0","id":1,"result":{}}\n', /未收到最终结果/],
        ['data: invalid\n\n', /JSON/],
        ['data: {"jsonrpc":"2.0","id":1,"error":{"message":"failed"}}\n\n', /failed/],
    ]) {
        const client = makeClient(async () => streamed(wire));
        await assert.rejects(client.request('tools/list'), expected);
    }
    const client = makeClient(async () => new Response('unavailable', { status: 503 }));
    await assert.rejects(client.request('tools/list'), /503/);
});

test('初始化去重，接受普通 JSON 响应并忽略其他进度 token', async () => {
    let initializes = 0;
    const client = makeClient(async (url, options) => {
        const body = JSON.parse(options.body);
        assert.equal(options.method, 'POST');
        assert.match(options.headers.Accept, /application\/json, text\/event-stream/);
        assert.equal(options.headers['MCP-Protocol-Version'], '2025-11-25');
        if (body.method === 'notifications/initialized') {
            assert.equal(body.id, undefined);
            return new Response(null, { status: 202 });
        }
        if (body.method === 'initialize') {
            initializes++;
            return Response.json({ jsonrpc: '2.0', id: body.id, result: { protocolVersion: '2025-11-25' } });
        }
        return streamed([
            { jsonrpc: '2.0', method: 'notifications/progress', params: { progressToken: 'other', message: '{"type":"content"}' } },
            { jsonrpc: '2.0', method: 'notifications/progress', params: { progressToken: body.params._meta.progressToken, message: '{"type":"content","data":"hello"}' } },
            { jsonrpc: '2.0', id: body.id, result: { content: [{ type: 'text', text: '{"answer":"hello"}' }] } }
        ].map(message => `data: ${JSON.stringify(message)}\n\n`).join(''));
    });
    const events = [];
    await Promise.all([client.initialize(), client.initialize()]);
    const result = await client.callTool('chat', {}, event => events.push(event));
    assert.equal(initializes, 1);
    assert.equal(events.length, 1);
    assert.equal(result.answer, 'hello');
});

test('浏览器客户端与真实 FastMCP 服务互通，进度在最终结果前交付', { skip: !process.env.MCP_TEST_URL }, async () => {
    const client = makeClient();
    let finished = false;
    const events = [];
    const pending = client.callTool('chat', { question: 'hello', session_id: 'browser' }, event => {
        assert.equal(finished, false);
        events.push(event);
    }).then(result => { finished = true; return result; });
    const result = await pending;
    assert.equal(events.length, 2);
    assert.equal(result.answer, events.map(event => event.data).join(''));
    await assert.rejects(client.callTool('chat', { question: 'error', session_id: 'browser-error' }), /模型调用失败/);
    const history = await client.callTool('get_session_history', { session_id: 'browser' });
    assert.equal(history.message_count, 2);
    await client.callTool('clear_session', { session_id: 'browser' });
    assert.equal((await client.callTool('get_session_history', { session_id: 'browser' })).message_count, 0);
    const diagnosis = await client.callTool('diagnose', { session_id: 'browser-diagnosis' });
    assert.equal(diagnosis.diagnosis.report, '# 系统正常');
});

test('网页快速/流式模式保存一次历史，诊断报告不会重复', { skip: !process.env.MCP_TEST_URL }, async () => {
    const scope = vm.createContext({
        console,
        document: { createElement: () => ({}), head: { appendChild() {} }, addEventListener() {} }
    });
    vm.runInContext(readFileSync('static/app.js', 'utf8'), scope);
    const App = vm.runInContext('SuperBizAgentApp', scope);
    const app = Object.create(App.prototype);
    app.mcpClient = makeClient();
    app.sessionId = 'web-ui';
    app.currentChatHistory = [];
    app.renderMarkdown = value => value;
    app.highlightCodeBlocks = () => {};
    app.scrollToBottom = () => {};
    const content = { innerHTML: '' };
    let completed = 0;
    const element = {
        querySelector: () => content,
        classList: { remove: name => { assert.equal(name, 'streaming'); completed++; } }
    };
    const messages = [];
    app.addMessage = (type, text, streaming) => {
        if (!streaming) messages.push({ type, text });
        return element;
    };
    let removed = 0;
    app.addLoadingMessage = () => ({ remove: () => { removed++; } });
    await app.sendQuickMessage('hello');
    assert.equal(removed, 1);
    assert.equal(messages.length, 1);
    assert.equal(messages[0].text, '你好，世界🌍\n{"ok": true}');
    await app.sendStreamMessage('hello');
    assert.equal(content.innerHTML, messages[0].text);
    assert.equal(completed, 1);
    assert.equal(app.currentChatHistory.length, 1);
    await assert.rejects(app.sendStreamMessage('error'), /模型调用失败/);
    assert.equal(app.currentChatHistory.length, 1);
    assert.equal(completed, 2);
    await assert.rejects(app.sendQuickMessage('error'), /模型调用失败/);
    assert.equal(removed, 2);
    const progress = [];
    const reports = [];
    app.updateAIOpsStreamContent = (element, text) => progress.push(text);
    app.updateAIOpsMessage = (element, text) => reports.push(text);
    await app.sendAIOpsRequest(element);
    assert.equal(progress.length, 2);
    assert.equal(reports.length, 1);
    assert.equal(reports[0].split('# 系统正常').length - 1, 1);
});

test('网页加载与删除历史通过 MCP，恢复消息内容和角色', { skip: !process.env.MCP_TEST_URL }, async () => {
    const scope = vm.createContext({
        console,
        document: { createElement: () => ({}), head: { appendChild() {} }, addEventListener() {} }
    });
    vm.runInContext(readFileSync('static/app.js', 'utf8'), scope);
    const App = vm.runInContext('SuperBizAgentApp', scope);
    const app = Object.create(App.prototype);
    app.mcpClient = makeClient();
    await app.mcpClient.callTool('chat', { question: 'history', session_id: 'ui-history' });
    app.currentChatHistory = [];
    app.chatHistories = [{ id: 'ui-history', messages: [] }];
    app.chatMessages = { innerHTML: '' };
    app.checkAndSetCentered = () => {};
    app.renderChatHistory = () => {};
    app.saveChatHistories = () => {};
    app.showNotification = () => {};
    app.generateSessionId = () => 'new-session';
    const rendered = [];
    app.addMessage = (type, text) => rendered.push({ type, text });
    await app.loadChatHistory('ui-history');
    assert.equal(app.currentChatHistory.length, 2);
    assert.equal(rendered[1].type, 'assistant');
    assert.equal(app.currentChatHistory[1].content, rendered[1].text);
    await app.deleteChatHistory('ui-history');
    assert.equal(app.currentChatHistory.length, 0);
    assert.equal(app.chatHistories.length, 0);
    assert.equal(app.sessionId, 'new-session');
    const history = await app.mcpClient.callTool('get_session_history', { session_id: 'ui-history' });
    assert.equal(history.message_count, 0);
});
