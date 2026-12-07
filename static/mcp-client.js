// 当前页面使用的 MCP 2025-11-25 Streamable HTTP 客户端。
// 每次 JSON-RPC 消息独立 POST；流式响应由进度通知和最终工具结果组成。
class MCPStreamableHTTPClient {
    constructor(url = '/mcp/') {
        this.url = url;
        this.protocolVersion = '2025-11-25';
        this.nextId = 1;
        this.initializing = null;
    }

    async initialize() {
        if (!this.initializing) {
            this.initializing = (async () => {
                const result = await this.request('initialize', {
                    protocolVersion: this.protocolVersion,
                    capabilities: {},
                    clientInfo: { name: 'super-biz-agent-web', version: '1.0.0' }
                });
                if (!['2025-03-26', '2025-06-18', '2025-11-25'].includes(result.protocolVersion)) {
                    throw new Error(`不支持的 MCP 协议版本: ${result.protocolVersion}`);
                }
                this.protocolVersion = result.protocolVersion;
                await this.request('notifications/initialized');
            })().catch(error => {
                this.initializing = null;
                throw error;
            });
        }
        await this.initializing;
    }

    async callTool(name, args, onEvent = () => {}) {
        await this.initialize();
        const progressToken = `web-${this.nextId}`;
        const result = await this.request('tools/call', {
            name,
            arguments: args,
            _meta: { progressToken }
        }, message => {
            if (message.method === 'notifications/progress' &&
                message.params?.progressToken === progressToken &&
                message.params.message) {
                onEvent(JSON.parse(message.params.message));
            }
        });
        if (result.isError) {
            throw new Error(result.content?.filter(item => item.type === 'text')
                .map(item => item.text).join('\n') || 'MCP 工具调用失败');
        }
        if (result.structuredContent) return result.structuredContent;
        const content = result.content?.find(item => item.type === 'text');
        if (!content) throw new Error('MCP 工具未返回结果');
        return JSON.parse(content.text);
    }

    async request(method, params, onNotification = () => {}) {
        const notification = method.startsWith('notifications/');
        const id = notification ? undefined : this.nextId++;
        const response = await fetch(this.url, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Accept': 'application/json, text/event-stream',
                'MCP-Protocol-Version': this.protocolVersion
            },
            body: JSON.stringify({ jsonrpc: '2.0', id, method, params })
        });
        if (!response.ok) {
            await response.body?.cancel();
            throw new Error(`MCP HTTP错误: ${response.status}`);
        }
        if (notification && response.status === 202) return;

        let result;
        let received = false;
        const handleMessage = message => {
            if (message.jsonrpc !== '2.0') throw new Error('无效的 MCP JSON-RPC 消息');
            if (message.id === id && !notification) {
                if (message.error) throw new Error(message.error.message || 'MCP 请求失败');
                if (!Object.hasOwn(message, 'result')) throw new Error('MCP 响应缺少结果');
                received = true;
                result = message.result;
            } else if (message.method) {
                onNotification(message);
            }
        };

        const contentType = response.headers.get('content-type') || '';
        if (contentType.includes('application/json')) {
            handleMessage(await response.json());
        } else if (contentType.includes('text/event-stream')) {
            for await (const message of this.readMessages(response)) {
                handleMessage(message);
                if (received) break;
            }
        } else {
            await response.body?.cancel();
            throw new Error(`不支持的 MCP 响应格式: ${contentType}`);
        }
        if (!received && !notification) throw new Error('MCP 响应中断，未收到最终结果');
        return result;
    }

    async *readMessages(response) {
        if (!response.body) throw new Error('浏览器未提供流式响应');
        const reader = response.body.getReader();
        const decoder = new TextDecoder('utf-8', { fatal: true });
        let buffer = '';
        let data = [];
        let ended = false;

        // 按完整事件解析，允许 UTF-8、多行 data 和 CR/LF 跨网络分片。
        const consumeLine = line => {
            if (line === '') {
                const payload = data.length ? data.join('\n') : null;
                data = [];
                return payload;
            }
            if (line.startsWith(':')) return null;
            const colon = line.indexOf(':');
            const field = colon < 0 ? line : line.slice(0, colon);
            let value = colon < 0 ? '' : line.slice(colon + 1);
            if (value.startsWith(' ')) value = value.slice(1);
            if (field === 'data') data.push(value);
            return null;
        };

        try {
            while (!ended) {
                const chunk = await reader.read();
                ended = chunk.done;
                buffer += ended ? decoder.decode() : decoder.decode(chunk.value, { stream: true });
                let match;
                while ((match = /\r\n|\r|\n/.exec(buffer))) {
                    if (!ended && match[0] === '\r' && match.index === buffer.length - 1) break;
                    const line = buffer.slice(0, match.index);
                    buffer = buffer.slice(match.index + match[0].length);
                    const payload = consumeLine(line);
                    if (payload !== null) yield JSON.parse(payload);
                }
            }
            // 未以空行结束的事件按 SSE 规范丢弃；request 会检测缺失的最终结果。
        } finally {
            try {
                if (!ended) await reader.cancel();
            } finally {
                reader.releaseLock();
            }
        }
    }
}
