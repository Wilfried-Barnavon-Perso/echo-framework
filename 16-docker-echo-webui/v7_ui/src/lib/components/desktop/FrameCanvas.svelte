<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import {
		JpegFrameQueue,
		MIN_H264_HEADER_BYTES,
		parseDesktopFrameHeader,
		type ParsedJpegFrame
	} from '$lib/utils/frameCanvasCodec';

	const MAX_DECODE_QUEUE_SIZE = 3;

	let canvas: HTMLCanvasElement | undefined = $state();
	let h264 = typeof VideoDecoder !== 'undefined';
	let h264Failed = false;
	let preferHardwareDecode = true;
	let decoder: VideoDecoder | null = null;
	let ctx2d: CanvasRenderingContext2D | null = null;
	let pendingFrame: VideoFrame | null = null;
	let pendingWidth = 0;
	let pendingHeight = 0;
	let paintRaf = 0;
	let destroyed = false;

	let jpegBusy = false;
	const jpegQueue = new JpegFrameQueue();

	export function supportsH264(): boolean {
		return h264 && !h264Failed;
	}

	function paint(image: CanvasImageSource, width: number, height: number, x: number, y: number) {
		if (!canvas) return;
		if (canvas.width !== width || canvas.height !== height) {
			canvas.width = width;
			canvas.height = height;
		}
		if (!ctx2d || ctx2d.canvas !== canvas) {
			ctx2d =
				canvas.getContext('2d', { alpha: false, desynchronized: true }) ??
				canvas.getContext('2d', { alpha: false });
		}
		if (!ctx2d) return;
		ctx2d.drawImage(image, x, y);
		canvas.dataset.hasFrame = '1';
	}

	function schedulePaint() {
		if (paintRaf || destroyed) return;
		paintRaf = requestAnimationFrame(() => {
			paintRaf = 0;
			const frame = pendingFrame;
			pendingFrame = null;
			if (!frame) return;
			try {
				if (!destroyed && canvas) {
					const width = frame.displayWidth || pendingWidth || canvas.width;
					const height = frame.displayHeight || pendingHeight || canvas.height;
					if (width > 0 && height > 0) {
						paint(frame, width, height, 0, 0);
					}
				}
			} finally {
				frame.close();
			}
		});
	}

	function stopVideo() {
		if (paintRaf) {
			cancelAnimationFrame(paintRaf);
			paintRaf = 0;
		}
		if (pendingFrame) {
			pendingFrame.close();
			pendingFrame = null;
		}
		if (decoder && decoder.state !== 'closed') {
			try {
				decoder.close();
			} catch {
				// Decoder already closed.
			}
		}
		decoder = null;
	}

	function decodeH264(packet: ArrayBuffer, configLength: number) {
		try {
			if (configLength > 0) {
				stopVideo();
				const description = new Uint8Array(packet, MIN_H264_HEADER_BYTES, configLength);
				const profile = Array.from(description.subarray(1, 4), (byte) =>
					byte.toString(16).padStart(2, '0')
				).join('');
				decoder = new VideoDecoder({
					output: (frame) => {
						if (destroyed) {
							frame.close();
							return;
						}
						pendingFrame?.close();
						pendingFrame = frame;
						schedulePaint();
					},
					error: () => {
						if (preferHardwareDecode) {
							preferHardwareDecode = false;
							stopVideo();
							return;
						}
						h264Failed = true;
						h264 = false;
						stopVideo();
					}
				});
				decoder.configure({
					codec: `avc1.${profile}`,
					description,
					optimizeForLatency: true,
					hardwareAcceleration: preferHardwareDecode ? 'prefer-hardware' : 'no-preference'
				});
			}
			if (!decoder || decoder.state === 'closed') {
				throw new Error('Video started without a configuration');
			}
			if (!configLength && decoder.decodeQueueSize > MAX_DECODE_QUEUE_SIZE) return;
			decoder.decode(
				new EncodedVideoChunk({
					type: configLength > 0 ? 'key' : 'delta',
					timestamp: performance.now() * 1000,
					data: new Uint8Array(packet, MIN_H264_HEADER_BYTES + configLength)
				})
			);
		} catch {
			if (preferHardwareDecode) {
				preferHardwareDecode = false;
				stopVideo();
				if (configLength > 0) {
					decodeH264(packet, configLength);
				}
				return;
			}
			h264Failed = true;
			h264 = false;
			stopVideo();
		}
	}

	async function decodeAndPaintJpeg(job: ParsedJpegFrame) {
		const image = await createImageBitmap(
			new Blob([new Uint8Array(job.packet, 12)], { type: 'image/jpeg' })
		);
		try {
			if (!destroyed && canvas) {
				paint(image, job.width, job.height, job.x, job.y);
			}
		} finally {
			image.close();
		}
	}

	export async function draw(packet: ArrayBuffer): Promise<void> {
		const parsed = parseDesktopFrameHeader(packet);
		if (parsed.kind === 'h264') {
			if (!h264 || h264Failed) return;
			pendingWidth = parsed.width;
			pendingHeight = parsed.height;
			decodeH264(parsed.packet, parsed.configLength);
			return;
		}

		if (jpegBusy) {
			jpegQueue.push(parsed);
			return;
		}
		jpegBusy = true;
		try {
			await decodeAndPaintJpeg(parsed);
			while (!destroyed && jpegQueue.length > 0) {
				const nextJob = jpegQueue.shift();
				if (nextJob) {
					await decodeAndPaintJpeg(nextJob);
				}
			}
		} finally {
			jpegBusy = false;
		}
	}

	onDestroy(() => {
		destroyed = true;
		jpegQueue.clear();
		stopVideo();
		ctx2d = null;
	});
</script>

<canvas bind:this={canvas} class="max-h-full max-w-full select-none" style="object-fit:contain"
></canvas>
