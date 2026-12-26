import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { get } from 'svelte/store';
import { toast } from 'svelte-sonner';

// Stub global WebSocket et localStorage/window minimaux (environnement node)
class FakeWebSocket {
	static CONNECTING = 0;
	static OPEN = 1;
	static CLOSING = 2;
	static CLOSED = 3;
	static instances: FakeWebSocket[] = [];

	readyState = FakeWebSocket.CONNECTING;
	url: string;
	sent: string[] = [];
	onopen: ((ev?: any) => void) | null = null;
	onmessage: ((ev: { data: string }) => void) | null = null;
	onerror: ((ev?: any) => void) | null = null;
	onclose: ((ev?: any) => void) | null = null;

	constructor(url: string) {
		this.url = url;
		FakeWebSocket.instances.push(this);
	}

	send(raw: string): void {
		this.sent.push(raw);
	}

	close(): void {
		this.readyState = FakeWebSocket.CLOSED;
		this.onclose?.();
	}

	simulateOpen(): void {
		this.readyState = FakeWebSocket.OPEN;
		this.onopen?.({});
	}

	simulateMessage(payload: Record<string, any>): void {
		this.onmessage?.({ data: JSON.stringify(payload) });
	}
}

describe('WM WebSocket sovereign interactions store', () => {
	const origWs = globalThis.WebSocket;
	const origFetch = globalThis.fetch;
	const origWindow = (globalThis as any).window;
	const origLocalStorage = (globalThis as any).localStorage;
	const origLocation = (globalThis as any).location;

	let echoStore: typeof import('$lib/stores/echo');
	let chatListStore: typeof import('$lib/stores/chatList');
	let stopStream: (() => void) | null = null;

	beforeEach(async () => {
		FakeWebSocket.instances = [];
		const storageMap = new Map<string, string>([['token', 'jwt-test-token']]);
		(globalThis as any).localStorage = {
			token: 'jwt-test-token',
			getItem: (k: string) => storageMap.get(k) ?? null,
			setItem: (k: string, v: string) => storageMap.set(k, v),
			removeItem: (k: string) => storageMap.delete(k)
		};
		(globalThis as any).location = {
			protocol: 'http:',
			host: 'localhost:8080',
			origin: 'http://localhost:8080'
		};
		(globalThis as any).window = {
			location: (globalThis as any).location,
			localStorage: (globalThis as any).localStorage,
			isSecureContext: true,
			dispatchEvent: vi.fn(),
			addEventListener: vi.fn(),
			removeEventListener: vi.fn()
		};
		(globalThis as any).WebSocket = FakeWebSocket;
		(globalThis as any).fetch = vi.fn(async (url: string) => {
			const u = String(url);
			const body = u.includes('pinned')
				? []
				: [
						{
							id: 'chat-1',
							title: 'Chat 1',
							updated_at: 1,
							created_at: 1,
							active: false,
							pending_approval: false
						}
					];
			return new Response(JSON.stringify(body), {
				status: 200,
				headers: { 'content-type': 'application/json' }
			});
		});

		vi.spyOn(toast, 'success').mockImplementation(() => undefined as any);
		vi.spyOn(toast, 'error').mockImplementation(() => undefined as any);
		vi.spyOn(toast, 'warning').mockImplementation(() => undefined as any);
		vi.spyOn(toast, 'info').mockImplementation(() => undefined as any);

		echoStore = await import('$lib/stores/echo');
		chatListStore = await import('$lib/stores/chatList');
	});

	afterEach(() => {
		stopStream?.();
		stopStream = null;
		vi.restoreAllMocks();
		globalThis.WebSocket = origWs;
		globalThis.fetch = origFetch;
		(globalThis as any).window = origWindow;
		(globalThis as any).localStorage = origLocalStorage;
		(globalThis as any).location = origLocation;
	});

	it('handles full WM WS lifecycle for interactions, tasks, pending_approval and toasts', async () => {
		// Seed chat list item via refreshChatList so setChatActive can update it
		await chatListStore.refreshChatList('jwt-test-token');

		const receivedTasks: Array<{ cid: string; tasks: any[] }> = [];
		const unsubTasks = echoStore.subscribeEchoChatTasks((cid, tasks) => {
			receivedTasks.push({ cid, tasks });
		});

		try {
			stopStream = echoStore.startEchoWmStream(() => 'chat-1');
			expect(FakeWebSocket.instances.length).toBe(1);
			const ws = FakeWebSocket.instances[0];

			ws.simulateOpen();
			expect(ws.sent.length).toBeGreaterThanOrEqual(1);
			const authFrame = JSON.parse(ws.sent[0]);
			expect(authFrame.type).toBe('auth');
			expect(authFrame.token).toBe('jwt-test-token');

			ws.simulateMessage({ type: 'wm_connected', client_id: 'c-1', user_id: 'u-1' });

			// echo_interaction_request (confirmation & request:user_input)
			ws.simulateMessage({
				type: 'echo_interaction_request',
				interaction_id: 'iid-1',
				chat_id: 'chat-1',
				message_id: 'msg-1',
				interaction_type: 'confirmation',
				data: { title: 'Confirm', message: 'Proceed?', timeout_ms: 15000 }
			});
			ws.simulateMessage({
				type: 'echo_interaction_request',
				interaction_id: 'iid-2',
				chat_id: 'chat-1',
				message_id: 'msg-2',
				interaction_type: 'request:user_input',
				data: { questions: [], timeout_ms: 15000 }
			});

			const pending = get(echoStore.echoPendingInteractions)['chat-1'];
			expect(pending).toHaveLength(2);
			expect(pending[0].id).toBe('iid-1');
			expect(pending[0].type).toBe('confirmation');
			expect(pending[1].id).toBe('iid-2');
			expect(pending[1].type).toBe('request:user_input');

			// echo_chat_pending_approval
			ws.simulateMessage({
				type: 'echo_chat_pending_approval',
				chat_id: 'chat-1',
				active: true,
				pending_approval: true
			});
			const updatedChat = get(chatListStore.chats)?.find((c) => c.id === 'chat-1') as any;
			expect(updatedChat?.active).toBe(true);
			expect(updatedChat?.pending_approval).toBe(true);

			// Clearing pending_approval with active: true preserves active state
			const folderEvents: Array<{ chatId: string; active: boolean; pendingApproval: boolean }> = [];
			const unregFolder = chatListStore.registerFolderChatActiveHandler(
				(cid, active, pendingApproval) => {
					folderEvents.push({ chatId: cid, active, pendingApproval });
					return true;
				}
			);
			ws.simulateMessage({
				type: 'echo_chat_pending_approval',
				chat_id: 'chat-1',
				pending_approval: false,
				active: true
			});
			const stillActiveChat = get(chatListStore.chats)?.find((c) => c.id === 'chat-1') as any;
			expect(stillActiveChat?.pending_approval).toBe(false);
			expect(stillActiveChat?.active).toBe(true);
			expect(folderEvents).toEqual([
				{ chatId: 'chat-1', active: true, pendingApproval: false }
			]);

			// Re-enable pending_approval, then clear without active field -> preserves active: true
			ws.simulateMessage({
				type: 'echo_chat_pending_approval',
				chat_id: 'chat-1',
				pending_approval: true,
				active: true
			});
			unregFolder();
			ws.simulateMessage({
				type: 'echo_chat_pending_approval',
				chat_id: 'chat-1',
				pending_approval: false
			});
			const fallbackActiveChat = get(chatListStore.chats)?.find((c) => c.id === 'chat-1') as any;
			expect(fallbackActiveChat?.pending_approval).toBe(false);
			expect(fallbackActiveChat?.active).toBe(true);
			// Unregistered folder handler must not receive subsequent event
			expect(folderEvents).toEqual([
				{ chatId: 'chat-1', active: true, pendingApproval: false },
				{ chatId: 'chat-1', active: true, pendingApproval: true }
			]);

			// echo_chat_tasks
			ws.simulateMessage({
				type: 'echo_chat_tasks',
				chat_id: 'chat-1',
				tasks: [{ id: '1', content: 'Ship Lot 4', status: 'in_progress' }]
			});
			expect(receivedTasks).toEqual([
				{ cid: 'chat-1', tasks: [{ id: '1', content: 'Ship Lot 4', status: 'in_progress' }] }
			]);

			// echo_toast
			ws.simulateMessage({ type: 'echo_toast', level: 'success', content: 'Saved' });
			ws.simulateMessage({ type: 'echo_toast', level: 'error', content: 'Boom' });
			ws.simulateMessage({ type: 'echo_toast', level: 'warning', content: 'Careful' });
			ws.simulateMessage({ type: 'echo_toast', level: 'info', content: 'FYI' });
			expect(toast.success).toHaveBeenCalledWith('Saved');
			expect(toast.error).toHaveBeenCalledWith('Boom');
			expect(toast.warning).toHaveBeenCalledWith('Careful');
			expect(toast.info).toHaveBeenCalledWith('FYI');

			// resolveEchoWmInteraction removes locally and sends RPC frame
			const resolvePromise = echoStore.resolveEchoWmInteraction('iid-1', true);
			expect(get(echoStore.echoPendingInteractions)['chat-1'].map((i) => i.id)).toEqual(['iid-2']);
			const rpcFrame = JSON.parse(ws.sent[ws.sent.length - 1]);
			expect(rpcFrame.type).toBe('rpc');
			expect(rpcFrame.payload).toEqual({
				action: 'interaction_response',
				interaction_id: 'iid-1',
				result: true
			});
			ws.simulateMessage({ type: 'rpc_ack', req_id: rpcFrame.req_id, result: { status: 'ok' } });
			await resolvePromise;

			// echo_interaction_done clears remaining item (multi-tab resolution)
			ws.simulateMessage({
				type: 'echo_interaction_done',
				interaction_id: 'iid-2',
				chat_id: 'chat-1'
			});
			expect(get(echoStore.echoPendingInteractions)['chat-1']).toBeUndefined();

			// stopEchoWmStream empties store
			ws.simulateMessage({
				type: 'echo_interaction_request',
				interaction_id: 'iid-3',
				chat_id: 'chat-1',
				message_id: 'msg-3',
				interaction_type: 'confirmation',
				data: { timeout_ms: 10000 }
			});
			expect(get(echoStore.echoPendingInteractions)['chat-1']).toHaveLength(1);
			echoStore.stopEchoWmStream();
			expect(get(echoStore.echoPendingInteractions)).toEqual({});
		} finally {
			unsubTasks();
		}
	});
});
