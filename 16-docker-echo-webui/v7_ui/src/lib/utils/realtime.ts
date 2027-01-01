// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export interface RealtimeCallBridgeOptions {
	url: string;
	token?: string;
	onEvent?: (event: Record<string, unknown>) => void;
	onAudio?: (data: ArrayBuffer) => void;
	onClose?: (code: number, reason: string) => void;
	onError?: (error: Event) => void;
}

export interface RealtimeCallBridge {
	readonly isOpen: boolean;
	sendJson(payload: Record<string, unknown>): void;
	sendAudio(chunk: ArrayBuffer | Uint8Array): void;
	close(): void;
}

export function createRealtimeCallBridge(
	options: RealtimeCallBridgeOptions
): RealtimeCallBridge {
	const protocols = options.token ? ['realtime', `bearer.${options.token}`] : undefined;
	const ws = new WebSocket(options.url, protocols);
	ws.binaryType = 'arraybuffer';

	ws.onmessage = (event) => {
		if (event.data instanceof ArrayBuffer) {
			options.onAudio?.(event.data);
			return;
		}
		if (typeof event.data === 'string') {
			try {
				const parsed = JSON.parse(event.data) as Record<string, unknown>;
				options.onEvent?.(parsed);
			} catch {
				// Ignore non-JSON control messages.
			}
		}
	};
	ws.onclose = (ev) => options.onClose?.(ev.code, ev.reason);
	ws.onerror = (ev) => options.onError?.(ev);

	return {
		get isOpen() {
			return ws.readyState === WebSocket.OPEN;
		},
		sendJson(payload: Record<string, unknown>) {
			if (ws.readyState === WebSocket.OPEN) {
				ws.send(JSON.stringify(payload));
			}
		},
		sendAudio(chunk: ArrayBuffer | Uint8Array) {
			if (ws.readyState === WebSocket.OPEN) {
				ws.send(chunk);
			}
		},
		close() {
			if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
				ws.close();
			}
		}
	};
}
