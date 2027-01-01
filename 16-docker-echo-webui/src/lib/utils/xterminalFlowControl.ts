// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const XTERMINAL_HIGH_WATERMARK_BYTES = 256 * 1024;
export const XTERMINAL_LOW_WATERMARK_BYTES = 64 * 1024;
export const XTERMINAL_RECONNECT_BASE_MS = 1_000;
export const XTERMINAL_RECONNECT_MAX_MS = 10_000;

export type TerminalCloseAction = 'auth_error' | 'closed' | 'reconnect';

export interface XTerminalFlowOptions {
	highWatermarkBytes?: number;
	lowWatermarkBytes?: number;
	reconnectBaseMs?: number;
	reconnectMaxMs?: number;
}

export class XTerminalFlowController {
	readonly highWatermarkBytes: number;
	readonly lowWatermarkBytes: number;
	readonly reconnectBaseMs: number;
	readonly reconnectMaxMs: number;

	cursor = 0;
	flowControlled = false;
	bufferedBytes = 0;
	paused = false;
	private ackPending = false;
	private reconnectDelay: number;
	outputPending: Promise<void> = Promise.resolve();

	constructor(options: XTerminalFlowOptions = {}) {
		this.highWatermarkBytes = options.highWatermarkBytes ?? XTERMINAL_HIGH_WATERMARK_BYTES;
		this.lowWatermarkBytes = options.lowWatermarkBytes ?? XTERMINAL_LOW_WATERMARK_BYTES;
		this.reconnectBaseMs = options.reconnectBaseMs ?? XTERMINAL_RECONNECT_BASE_MS;
		this.reconnectMaxMs = options.reconnectMaxMs ?? XTERMINAL_RECONNECT_MAX_MS;
		this.reconnectDelay = this.reconnectBaseMs;
	}

	enableFlowControl(): void {
		this.flowControlled = true;
	}

	get currentReconnectDelay(): number {
		return this.reconnectDelay;
	}

	resetReconnectDelay(): void {
		this.reconnectDelay = this.reconnectBaseMs;
	}

	nextReconnectDelay(): number {
		const current = this.reconnectDelay;
		this.reconnectDelay = Math.min(this.reconnectDelay * 2, this.reconnectMaxMs);
		return current;
	}

	interpretCloseCode(code: number): TerminalCloseAction {
		if (code === 4001 || code === 4003) return 'auth_error';
		if (code === 1000 || code === 4004) return 'closed';
		return 'reconnect';
	}

	private scheduleAck(emitAck: (cursor: number) => void): void {
		if (!this.flowControlled || this.ackPending || this.paused) return;
		this.ackPending = true;
		queueMicrotask(() => {
			this.ackPending = false;
			if (!this.paused) {
				emitAck(this.cursor);
			}
		});
	}

	enqueueChunk(
		byteLength: number,
		endCursor: number | null,
		writeFn: () => Promise<void> | void,
		emitAck: (cursor: number) => void
	): Promise<void> {
		this.bufferedBytes += Math.max(0, byteLength);
		if (this.bufferedBytes >= this.highWatermarkBytes) {
			this.paused = true;
		}
		this.outputPending = this.outputPending.then(async () => {
			try {
				await writeFn();
			} finally {
				this.bufferedBytes = Math.max(0, this.bufferedBytes - Math.max(0, byteLength));
				if (this.paused && this.bufferedBytes <= this.lowWatermarkBytes) {
					this.paused = false;
				}
				if (endCursor !== null) {
					this.cursor = endCursor;
					this.scheduleAck(emitAck);
				}
				this.resetReconnectDelay();
			}
		});
		return this.outputPending;
	}

	reset(): void {
		this.cursor = 0;
		this.flowControlled = false;
		this.bufferedBytes = 0;
		this.paused = false;
		this.ackPending = false;
		this.reconnectDelay = this.reconnectBaseMs;
		this.outputPending = Promise.resolve();
	}
}
