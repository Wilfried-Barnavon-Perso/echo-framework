// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { TerminalConnection } from './index';

export const TERMINAL_ASSIGN_TIMEOUT_MS = 10_000;
export const TERMINAL_HEARTBEAT_MS = 25_000;

export interface TerminalSocketResumeOptions {
	resume: true;
	cursor: number;
	flow_control?: true;
}

export interface TerminalControlMessage {
	type: string;
	end?: number;
	truncated?: boolean;
	chat_id?: string;
	error?: string;
	[key: string]: unknown;
}

export function parseTerminalControlMessage(raw: string): TerminalControlMessage | null {
	try {
		const parsed = JSON.parse(raw);
		if (!parsed || typeof parsed !== 'object' || typeof parsed.type !== 'string') {
			return null;
		}
		if (parsed.type === 'pong' || parsed.type === 'chat') {
			return null;
		}
		return parsed as TerminalControlMessage;
	} catch {
		return null;
	}
}

export function assignTerminalChat(
	socket: WebSocket,
	chatId: string,
	timeoutMs = TERMINAL_ASSIGN_TIMEOUT_MS
): Promise<void> {
	return new Promise((resolve, reject) => {
		const finish = (error?: Error) => {
			clearTimeout(timeout);
			socket.removeEventListener('message', onMessage);
			socket.removeEventListener('close', onClose);
			if (error) reject(error);
			else resolve();
		};
		const onMessage = (event: MessageEvent) => {
			if (typeof event.data !== 'string') return;
			try {
				const data = JSON.parse(event.data);
				if (data?.type !== 'chat') return;
				if (data.error) finish(new Error(String(data.error)));
				else if (data.chat_id === chatId) finish();
			} catch {
				// Terminal output frames are not JSON control messages.
			}
		};
		const onClose = () => finish(new Error('Terminal disconnected before joining the chat'));
		const timeout = setTimeout(
			() => finish(new Error('Terminal did not confirm the chat update')),
			timeoutMs
		);
		socket.addEventListener('message', onMessage);
		socket.addEventListener('close', onClose);
		try {
			socket.send(JSON.stringify({ type: 'chat', chat_id: chatId }));
		} catch (error) {
			finish(error instanceof Error ? error : new Error(String(error)));
		}
	});
}

export function openTerminalSocket(
	connection: Pick<TerminalConnection, 'baseUrl' | 'key'>,
	chatId: string | null,
	path: string,
	onOpen?: (socket: WebSocket) => void,
	resume?: TerminalSocketResumeOptions
): WebSocket {
	const base = typeof location !== 'undefined' ? location.href : 'http://localhost';
	const url = new URL(`${connection.baseUrl.replace(/\/$/, '')}${path}`, base);
	url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
	const socket = new WebSocket(url);
	socket.binaryType = 'arraybuffer';
	let heartbeatTimer: ReturnType<typeof setInterval> | null = null;

	const stopHeartbeat = () => {
		if (heartbeatTimer !== null) {
			clearInterval(heartbeatTimer);
			heartbeatTimer = null;
		}
	};

	socket.addEventListener('open', () => {
		socket.send(
			JSON.stringify({
				...resume,
				type: 'auth',
				token: connection.key.trim(),
				chat_id: chatId ?? ''
			})
		);
		stopHeartbeat();
		heartbeatTimer = setInterval(() => {
			if (socket.readyState === WebSocket.OPEN) {
				socket.send(JSON.stringify({ type: 'ping' }));
			}
		}, TERMINAL_HEARTBEAT_MS);
		onOpen?.(socket);
	});
	socket.addEventListener('close', stopHeartbeat);
	socket.addEventListener('error', stopHeartbeat);
	return socket;
}
