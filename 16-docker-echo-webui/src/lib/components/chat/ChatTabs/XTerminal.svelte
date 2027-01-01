<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { Terminal } from '@xterm/xterm';
	import { FitAddon } from '@xterm/addon-fit';
	import { WebLinksAddon } from '@xterm/addon-web-links';
	import { WebglAddon } from '@xterm/addon-webgl';
	import '@xterm/xterm/css/xterm.css';
	import {
		getTerminalSession,
		TerminalRequestError,
		type TerminalConnection
	} from '$lib/apis/terminal';
	import {
		assignTerminalChat,
		openTerminalSocket,
		parseTerminalControlMessage
	} from '$lib/apis/terminal/socket';
	import { XTerminalFlowController } from '$lib/utils/xterminalFlowControl';

	interface Props {
		connection: TerminalConnection;
		chatId?: string | null;
		sessionId?: string;
		overlay?: boolean;
		active?: boolean;
		readOnly?: boolean;
		connected?: boolean;
		connecting?: boolean;
		onUnavailable?: (message: string, status?: number) => void;
		onClosed?: () => void;
	}

	let {
		connection,
		chatId = null,
		sessionId = '',
		overlay = false,
		active = true,
		readOnly = false,
		connected = $bindable(false),
		connecting = $bindable(false),
		onUnavailable = () => {},
		onClosed = () => {}
	}: Props = $props();

	const i18n: Writable<i18nType> = getContext('i18n');
	const flow = new XTerminalFlowController();

	let terminalEl: HTMLDivElement | undefined = $state();
	let term: Terminal | null = null;
	let fitAddon: FitAddon | null = null;
	let ws: WebSocket | null = null;
	let resizeObserver: ResizeObserver | null = null;
	let themeObserver: MutationObserver | null = null;
	let destroyed = false;
	let reconnecting = $state(false);
	let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
	let reportedActive: boolean | null = null;
	let outputEnd: number | null = null;
	let sessionChatId: string | null = null;
	let bindingChat: Promise<void> | null = null;
	let finishConnection: (ready: boolean) => void = () => {};
	const connectionReady = new Promise<boolean>((resolve) => {
		finishConnection = resolve;
	});

	export async function bindChat(id: string): Promise<void> {
		if (readOnly || destroyed || sessionChatId === id) return;
		if (sessionChatId) throw new Error('Terminal already belongs to another chat');
		if (!(await connectionReady) || !ws) throw new Error('Terminal is not connected');
		if (!bindingChat) {
			bindingChat = assignTerminalChat(ws, id)
				.then(() => {
					sessionChatId = id;
				})
				.finally(() => {
					bindingChat = null;
				});
		}
		await bindingChat;
		if (sessionChatId !== id) throw new Error('Terminal already belongs to another chat');
	}

	export function write(output: string): void {
		if (!term || destroyed) return;
		const following = term.buffer.active.viewportY >= term.buffer.active.baseY;
		term.write(output, () => {
			if (following) term?.scrollToBottom();
		});
	}

	function reportActivity(visible: boolean) {
		if (readOnly || !connected || ws?.readyState !== WebSocket.OPEN) return;
		const isActive = visible && !document.hidden;
		if (reportedActive === isActive) return;
		ws.send(JSON.stringify({ type: 'activity', active: isActive }));
		reportedActive = isActive;
	}

	const reportVisibility = () => reportActivity(active);

	function disconnect() {
		finishConnection(false);
		connected = false;
		connecting = false;
		reportedActive = null;
	}

	function fit() {
		if (active && terminalEl?.clientWidth && terminalEl?.clientHeight) {
			fitAddon?.fit();
		}
	}

	function updateTheme() {
		if (!term) return;
		term.options.theme = document.documentElement.classList.contains('dark')
			? {
					background: '#00000000',
					foreground: '#c0c0c0',
					cursor: '#ffffff',
					cursorAccent: '#171717',
					selectionBackground: '#444444'
				}
			: {
					background: '#ffffff',
					foreground: '#171717',
					cursor: '#171717',
					cursorAccent: '#ffffff',
					selectionBackground: '#bfdbfe'
				};
	}

	async function connect() {
		connecting = true;
		try {
			if (!sessionId) throw new Error('Session no longer available');
			await getTerminalSession(connection, sessionChatId, sessionId);
			if (destroyed) return;
			ws = openTerminalSocket(
				connection,
				sessionChatId,
				`/api/terminals/${encodeURIComponent(sessionId)}`,
				() => {
					if (destroyed) return;
					connected = true;
					reconnecting = false;
					connecting = false;
					finishConnection(true);
					reportActivity(active);
					fit();
					if (active) term?.focus();
					if (term) {
						ws?.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows }));
					}
				},
				{ resume: true, cursor: flow.cursor, flow_control: true }
			);
			const socket = ws;
			socket.onmessage = (event) => {
				if (destroyed) return;
				if (typeof event.data === 'string') {
					const message = parseTerminalControlMessage(event.data);
					if (!message) {
						if (!event.data.startsWith('{')) write(event.data);
						return;
					}
					if (message.type === 'flow_control') {
						flow.enableFlowControl();
						return;
					}
					if (message.type === 'output') {
						outputEnd = typeof message.end === 'number' ? message.end : null;
						if (message.truncated) write('\r\n[Earlier output is no longer available]\r\n');
						return;
					}
					write(event.data);
					return;
				}
				if (event.data instanceof ArrayBuffer) {
					const data = new Uint8Array(event.data);
					const end = outputEnd;
					outputEnd = null;
					void flow.enqueueChunk(
						data.byteLength,
						end,
						() =>
							new Promise<void>((resolve) => {
								if (!term || destroyed) {
									resolve();
									return;
								}
								term.write(data, resolve);
							}),
						(cursor) => {
							if (socket.readyState === WebSocket.OPEN) {
								socket.send(JSON.stringify({ type: 'ack', cursor }));
							}
						}
					);
				}
			};
			socket.onclose = async (event) => {
				disconnect();
				await flow.outputPending;
				if (destroyed) return;
				const action = flow.interpretCloseCode(event.code);
				if (action === 'auth_error') {
					reconnecting = false;
					onUnavailable($i18n.t('echo.terminal_ui.access_denied'), 403);
					write(`\r\n[${$i18n.t('echo.terminal_ui.access_denied_detail')}]\r\n`);
					return;
				}
				if (action === 'closed') {
					reconnecting = false;
					onClosed();
					write(`\x1b[999B\r\n\x1b[90m[${$i18n.t('echo.terminal_ui.closed')}]\x1b[0m\r\n`);
					return;
				}
				reconnecting = true;
				const delay = flow.nextReconnectDelay();
				reconnectTimer = setTimeout(() => void connect(), delay);
			};
			socket.onerror = () => {
				if (!destroyed) disconnect();
			};
		} catch (error) {
			if (destroyed) return;
			disconnect();
			if (error instanceof TerminalRequestError && error.status === 404) {
				reconnecting = false;
				onClosed();
				write(`\x1b[90m[${$i18n.t('echo.terminal_ui.closed_expired')}]\x1b[0m\r\n`);
				return;
			}
			onUnavailable(String(error), error instanceof TerminalRequestError ? error.status : undefined);
			write(`\r\n\x1b[31m[${error}]\x1b[0m\r\n`);
		}
	}

	$effect(() => {
		if (term) {
			term.options.disableStdin = readOnly;
			term.options.cursorBlink = !readOnly;
		}
	});

	$effect(() => {
		if (active && term) requestAnimationFrame(fit);
		if (connected) reportActivity(active);
	});

	onMount(() => {
		sessionChatId = chatId;
		document.addEventListener('visibilitychange', reportVisibility);
		term = new Terminal({
			allowTransparency: true,
			cursorBlink: !readOnly,
			disableStdin: readOnly,
			fontSize: 13,
			fontFamily:
				"'JetBrains Mono', 'Fira Code', 'Cascadia Code', Menlo, Monaco, 'Courier New', monospace",
			minimumContrastRatio: 4.5,
			scrollback: 5000
		});
		updateTheme();
		themeObserver = new MutationObserver(updateTheme);
		themeObserver.observe(document.documentElement, {
			attributes: true,
			attributeFilter: ['class']
		});
		fitAddon = new FitAddon();
		term.loadAddon(fitAddon);
		term.loadAddon(new WebLinksAddon());
		if (terminalEl) {
			term.open(terminalEl);
			resizeObserver = new ResizeObserver(fit);
			resizeObserver.observe(terminalEl);
		}
		try {
			const webgl = new WebglAddon();
			webgl.onContextLoss(() => webgl.dispose());
			term.loadAddon(webgl);
		} catch {
			// Fallback to canvas renderer when WebGL is unavailable.
		}
		requestAnimationFrame(fit);
		term.onData((data) => {
			if (!readOnly && ws?.readyState === WebSocket.OPEN) {
				ws.send(new TextEncoder().encode(data));
			}
		});
		term.onBinary((data) => {
			if (!readOnly && ws?.readyState === WebSocket.OPEN) {
				ws.send(Uint8Array.from(data, (char) => char.charCodeAt(0) & 0xff));
			}
		});
		term.onResize(({ cols, rows }) => {
			if (!readOnly && active && ws?.readyState === WebSocket.OPEN) {
				ws.send(JSON.stringify({ type: 'resize', cols, rows }));
			}
		});
		if (sessionId) {
			void connect();
		}
	});

	onDestroy(() => {
		document.removeEventListener('visibilitychange', reportVisibility);
		destroyed = true;
		if (reconnectTimer) clearTimeout(reconnectTimer);
		disconnect();
		ws?.close();
		resizeObserver?.disconnect();
		themeObserver?.disconnect();
		term?.dispose();
		term = null;
	});
</script>

<div
	class="terminal-view relative h-full min-h-0 bg-white transition-opacity dark:bg-transparent"
	class:opacity-60={readOnly}
	class:saturate-50={readOnly}
>
	{#if reconnecting}
		<div
			class="absolute right-2 top-1 z-10 rounded bg-white/90 px-2 py-1 text-xs text-gray-600 dark:bg-gray-900/90 dark:text-gray-300"
			role="status"
		>
			{$i18n.t('echo.terminal_ui.reconnecting')}
		</div>
	{/if}
	<div
		bind:this={terminalEl}
		class="absolute inset-0 pl-2 pr-0.5"
		class:pointer-events-none={overlay}
	></div>
</div>

<style>
	.terminal-view :global(.xterm-viewport) {
		background-color: transparent;
	}
</style>
