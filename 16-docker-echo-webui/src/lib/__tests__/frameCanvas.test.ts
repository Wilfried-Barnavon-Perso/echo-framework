// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	JpegFrameQueue,
	MAX_DESKTOP_DIMENSION,
	MAX_JPEG_QUEUE_SIZE,
	parseDesktopFrameHeader
} from '$lib/utils/frameCanvasCodec';

function makePacket(
	width: number,
	height: number,
	x: number,
	y: number,
	w: number,
	h: number,
	extraBytes: number[] = [0xff]
): ArrayBuffer {
	const buf = new ArrayBuffer(12 + extraBytes.length);
	const view = new DataView(buf);
	view.setUint16(0, width, false);
	view.setUint16(2, height, false);
	view.setUint16(4, x, false);
	view.setUint16(6, y, false);
	view.setUint16(8, w, false);
	view.setUint16(10, h, false);
	new Uint8Array(buf, 12).set(extraBytes);
	return buf;
}

describe('frameCanvasCodec', () => {
	it('rejects packets shorter than 13 bytes', () => {
		expect(() => parseDesktopFrameHeader(new ArrayBuffer(12))).toThrow('Invalid screen update');
	});

	it('validates 1..8192 dimensions and rectangle bounds', () => {
		expect(() => parseDesktopFrameHeader(makePacket(0, 100, 0, 0, 0, 0, [0, 0]))).toThrow(
			'Invalid screen dimensions'
		);
		expect(() =>
			parseDesktopFrameHeader(makePacket(MAX_DESKTOP_DIMENSION + 1, 100, 0, 0, 10, 10))
		).toThrow('Invalid screen dimensions');
		expect(() => parseDesktopFrameHeader(makePacket(100, 100, 90, 0, 20, 10))).toThrow(
			'Invalid screen dimensions'
		);
	});

	it('parses H.264 packets when w===0 and h===0 with configLength at offset 12', () => {
		expect(() => parseDesktopFrameHeader(makePacket(1280, 720, 0, 0, 0, 0, [0]))).toThrow(
			'Invalid H.264 screen update'
		);

		const packet = makePacket(1280, 720, 0, 0, 0, 0, [0x00, 0x04, 1, 2, 3, 4, 0xaa]);
		const parsed = parseDesktopFrameHeader(packet);
		expect(parsed.kind).toBe('h264');
		if (parsed.kind === 'h264') {
			expect(parsed.width).toBe(1280);
			expect(parsed.height).toBe(720);
			expect(parsed.configLength).toBe(4);
		}
	});

	it('bounds JpegFrameQueue to 6 and replaces queue on full-frame update', () => {
		const queue = new JpegFrameQueue();
		const tile = parseDesktopFrameHeader(makePacket(800, 600, 10, 10, 100, 100, [0xff, 0xd8]));
		if (tile.kind !== 'jpeg') throw new Error('Expected jpeg tile');

		for (let i = 0; i < MAX_JPEG_QUEUE_SIZE; i++) {
			expect(queue.push(tile)).toBe(true);
		}
		expect(queue.length).toBe(MAX_JPEG_QUEUE_SIZE);
		expect(queue.push(tile)).toBe(false);

		const full = parseDesktopFrameHeader(makePacket(800, 600, 0, 0, 800, 600, [0xff, 0xd8]));
		if (full.kind !== 'jpeg') throw new Error('Expected jpeg full frame');
		expect(full.isFullFrame).toBe(true);
		expect(queue.push(full)).toBe(true);
		expect(queue.length).toBe(1);
		expect(queue.shift()).toBe(full);
	});
});
