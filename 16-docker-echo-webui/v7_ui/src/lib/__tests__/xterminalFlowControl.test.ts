// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import { XTerminalFlowController } from '$lib/utils/xterminalFlowControl';

describe('XTerminalFlowController', () => {
	it('tracks cumulative bytes, high/low watermarks, and microtask ack emission', async () => {
		const controller = new XTerminalFlowController({
			highWatermarkBytes: 100,
			lowWatermarkBytes: 40
		});
		controller.enableFlowControl();

		const acks: number[] = [];
		const order: string[] = [];

		const p1 = controller.enqueueChunk(
			60,
			60,
			() => {
				order.push('write-1');
			},
			(cursor) => acks.push(cursor)
		);
		expect(controller.paused).toBe(false);

		const p2 = controller.enqueueChunk(
			50,
			110,
			() => {
				order.push('write-2');
			},
			(cursor) => acks.push(cursor)
		);
		expect(controller.paused).toBe(true);
		expect(controller.bufferedBytes).toBe(110);

		await Promise.all([p1, p2]);
		await Promise.resolve();

		expect(order).toEqual(['write-1', 'write-2']);
		expect(controller.bufferedBytes).toBe(0);
		expect(controller.paused).toBe(false);
		expect(controller.cursor).toBe(110);
		expect(acks).toEqual([110]);
	});

	it('computes exponential reconnect backoff capped between 1s and 10s', () => {
		const controller = new XTerminalFlowController();
		expect(controller.nextReconnectDelay()).toBe(1000);
		expect(controller.nextReconnectDelay()).toBe(2000);
		expect(controller.nextReconnectDelay()).toBe(4000);
		expect(controller.nextReconnectDelay()).toBe(8000);
		expect(controller.nextReconnectDelay()).toBe(10000);
		expect(controller.nextReconnectDelay()).toBe(10000);

		controller.resetReconnectDelay();
		expect(controller.nextReconnectDelay()).toBe(1000);
	});

	it('interprets WebSocket close codes accurately', () => {
		const controller = new XTerminalFlowController();
		expect(controller.interpretCloseCode(4001)).toBe('auth_error');
		expect(controller.interpretCloseCode(4003)).toBe('auth_error');
		expect(controller.interpretCloseCode(1000)).toBe('closed');
		expect(controller.interpretCloseCode(4004)).toBe('closed');
		expect(controller.interpretCloseCode(1006)).toBe('reconnect');
		expect(controller.interpretCloseCode(1011)).toBe('reconnect');
	});
});
