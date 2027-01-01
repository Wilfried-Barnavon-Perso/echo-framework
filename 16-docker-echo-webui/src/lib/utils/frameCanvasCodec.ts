// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const MIN_DESKTOP_HEADER_BYTES = 13;
export const MIN_H264_HEADER_BYTES = 14;
export const MAX_DESKTOP_DIMENSION = 8_192;
export const MAX_JPEG_QUEUE_SIZE = 6;

export interface ParsedH264Frame {
	kind: 'h264';
	width: number;
	height: number;
	configLength: number;
	packet: ArrayBuffer;
}

export interface ParsedJpegFrame {
	kind: 'jpeg';
	width: number;
	height: number;
	x: number;
	y: number;
	w: number;
	h: number;
	isFullFrame: boolean;
	packet: ArrayBuffer;
}

export type ParsedDesktopFrame = ParsedH264Frame | ParsedJpegFrame;

export function parseDesktopFrameHeader(packet: ArrayBuffer): ParsedDesktopFrame {
	if (packet.byteLength < MIN_DESKTOP_HEADER_BYTES) {
		throw new Error('Invalid screen update');
	}
	const view = new DataView(packet);
	const width = view.getUint16(0, false);
	const height = view.getUint16(2, false);
	const x = view.getUint16(4, false);
	const y = view.getUint16(6, false);
	const w = view.getUint16(8, false);
	const h = view.getUint16(10, false);

	if (
		width < 1 ||
		height < 1 ||
		width > MAX_DESKTOP_DIMENSION ||
		height > MAX_DESKTOP_DIMENSION ||
		x + w > width ||
		y + h > height
	) {
		throw new Error('Invalid screen dimensions');
	}

	if (w === 0 && h === 0) {
		if (packet.byteLength < MIN_H264_HEADER_BYTES) {
			throw new Error('Invalid H.264 screen update');
		}
		const configLength = view.getUint16(12, false);
		if (MIN_H264_HEADER_BYTES + configLength > packet.byteLength) {
			throw new Error('Invalid H.264 configuration packet');
		}
		return { kind: 'h264', width, height, configLength, packet };
	}

	const isFullFrame = x === 0 && y === 0 && w === width && h === height;
	return { kind: 'jpeg', width, height, x, y, w, h, isFullFrame, packet };
}

export class JpegFrameQueue {
	readonly maxSize: number;
	private items: ParsedJpegFrame[] = [];

	constructor(maxSize = MAX_JPEG_QUEUE_SIZE) {
		this.maxSize = maxSize;
	}

	get length(): number {
		return this.items.length;
	}

	push(job: ParsedJpegFrame): boolean {
		if (job.isFullFrame) {
			this.items = [job];
			return true;
		}
		if (this.items.length >= this.maxSize) {
			return false;
		}
		this.items.push(job);
		return true;
	}

	shift(): ParsedJpegFrame | undefined {
		return this.items.shift();
	}

	clear(): void {
		this.items = [];
	}
}
