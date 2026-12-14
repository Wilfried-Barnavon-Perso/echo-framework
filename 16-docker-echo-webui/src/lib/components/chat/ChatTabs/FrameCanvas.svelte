<script lang="ts">
	import { onDestroy } from 'svelte';
	let canvas: HTMLCanvasElement;
	// Browsers only offer WebCodecs over HTTPS or localhost; the server sends JPEG otherwise.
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

	type JpegJob = {
		packet: ArrayBuffer;
		width: number;
		height: number;
		x: number;
		y: number;
	};
	let jpegBusy = false;
	let jpegQueue: JpegJob[] = [];

	export const supportsH264 = () => h264 && !h264Failed;

	const paint = (image: CanvasImageSource, width: number, height: number, x: number, y: number) => {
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
	};

	const schedulePaint = () => {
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
	};

	const stopVideo = () => {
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
				// Ignore already-closed decoder
			}
		}
		decoder = null;
	};

	onDestroy(() => {
		destroyed = true;
		jpegQueue = [];
		stopVideo();
		ctx2d = null;
	});

	const decodeH264 = (packet: ArrayBuffer, configLength: number) => {
		try {
			if (configLength > 0) {
				stopVideo();
				if (packet.byteLength < 14 + configLength) {
					throw new Error('Invalid H.264 configuration packet');
				}
				const description = new Uint8Array(packet, 14, configLength);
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
			if (!configLength && decoder.decodeQueueSize > 3) return;
			decoder.decode(
				new EncodedVideoChunk({
					type: configLength > 0 ? 'key' : 'delta',
					timestamp: performance.now() * 1000,
					data: new Uint8Array(packet, 14 + configLength)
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
	};

	const decodeAndPaintJpeg = async (job: JpegJob) => {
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
	};

	export const draw = async (packet: ArrayBuffer) => {
		if (packet.byteLength < 13) throw new Error('Invalid screen update');
		const header = new DataView(packet);
		const [width, height, x, y, w, h] = Array.from({ length: 6 }, (_, i) =>
			header.getUint16(i * 2)
		);
		if (!width || !height || width > 8192 || height > 8192 || x + w > width || y + h > height)
			throw new Error('Invalid screen dimensions');
		if (!w && !h) {
			if (!h264 || h264Failed) return;
			if (packet.byteLength < 14) throw new Error('Invalid screen update');
			pendingWidth = width;
			pendingHeight = height;
			decodeH264(packet, header.getUint16(12));
			return;
		}
		const job: JpegJob = { packet, width, height, x, y };
		if (jpegBusy) {
			const isFullFrame = x === 0 && y === 0 && w === width && h === height;
			if (isFullFrame) {
				jpegQueue = [job];
			} else if (jpegQueue.length < 6) {
				jpegQueue.push(job);
			}
			return;
		}
		jpegBusy = true;
		try {
			await decodeAndPaintJpeg(job);
			while (!destroyed && jpegQueue.length > 0) {
				const nextJob = jpegQueue.shift();
				if (nextJob) {
					await decodeAndPaintJpeg(nextJob);
				}
			}
		} finally {
			jpegBusy = false;
		}
	};
</script>

<canvas bind:this={canvas} class="max-h-full max-w-full select-none" style="object-fit:contain"
></canvas>
