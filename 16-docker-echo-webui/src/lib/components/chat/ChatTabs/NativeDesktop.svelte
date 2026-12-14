<script lang="ts">
	import { onDestroy } from 'svelte';
	import FrameCanvas from './FrameCanvas.svelte';
	import { buildRemoteKeyPayload, isPasteShortcut } from '$lib/utils/remoteKeyboard';
	export let send: (message: Record<string, unknown>) => void;
	export let interactive = true;
	export let hideCursor = false;
	export let clipboardEnabled = false;
	export let onZoomChange: ((zoom: number) => void) | null = null;
	const MIN_ZOOM = 1;
	const MAX_ZOOM = 4;
	let surface: HTMLDivElement;
	let frames: FrameCanvas;
	let touchInput: HTMLInputElement | null = null;
	let pending: Record<string, unknown> | null = null;
	let frame = 0;
	let zoom = 1;
	let panX = 0;
	let panY = 0;
	const activePointers = new Map<number, { x: number; y: number }>();
	let pinch: {
		dist: number;
		zoom: number;
		midX: number;
		midY: number;
		panX: number;
		panY: number;
	} | null = null;
	let panDrag: { id: number; x: number; y: number; panX: number; panY: number } | null = null;
	let gestureLock = false;

	const clampPan = () => {
		if (zoom <= 1) {
			panX = 0;
			panY = 0;
			return;
		}
		const rect = surface?.getBoundingClientRect();
		if (!rect?.width || !rect.height) return;
		const maxX = ((zoom - 1) * rect.width) / 2;
		const maxY = ((zoom - 1) * rect.height) / 2;
		panX = Math.max(-maxX, Math.min(maxX, panX));
		panY = Math.max(-maxY, Math.min(maxY, panY));
	};

	const setZoom = (next: number) => {
		const clamped = Math.round(Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, next)) * 100) / 100;
		zoom = clamped;
		clampPan();
		onZoomChange?.(zoom);
	};

	export const draw = (packet: ArrayBuffer) => frames.draw(packet);
	export const supportsH264 = () => frames.supportsH264();
	export const zoomBy = (delta: number) => setZoom(zoom + delta);
	export const resetZoom = () => {
		zoom = 1;
		panX = 0;
		panY = 0;
		onZoomChange?.(1);
	};
	export const openTouchKeyboard = () => {
		if (!interactive) return;
		touchInput?.focus({ preventScroll: true });
	};
	const flush = () => {
		cancelAnimationFrame(frame);
		if (pending) send(pending);
		pending = null;
		frame = 0;
	};
	const position = (event: MouseEvent) => {
		const canvas = surface.querySelector('canvas');
		const box = canvas?.getBoundingClientRect();
		if (!canvas || canvas.dataset.hasFrame !== '1' || canvas.width <= 0 || canvas.height <= 0 || !box?.width || !box.height) return null;
		const x = Math.max(
			0,
			Math.min(
				canvas.width - 1,
				Math.floor(((event.clientX - box.left) * canvas.width) / box.width)
			)
		);
		const y = Math.max(
			0,
			Math.min(
				canvas.height - 1,
				Math.floor(((event.clientY - box.top) * canvas.height) / box.height)
			)
		);
		return {
			canvas,
			box,
			mouse: { type: 'mouse', x, y, buttons: event.buttons & 7 } as Record<string, unknown>
		};
	};
	const pointer = (event: PointerEvent) => {
		if (!interactive) return;
		const pos = position(event);
		if (!pos) return;
		if (event.type === 'pointerdown') {
			event.preventDefault();
			surface.focus();
			surface.setPointerCapture(event.pointerId);
		}
		pending = pos.mouse;
		if (event.type !== 'pointermove') flush();
		else if (!frame) frame = requestAnimationFrame(flush);
	};
	const onPointerDown = (event: PointerEvent) => {
		activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
		if (activePointers.size === 2) {
			if (interactive) release();
			gestureLock = true;
			panDrag = null;
			const pts = Array.from(activePointers.values());
			const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) || 1;
			pinch = {
				dist,
				zoom,
				midX: (pts[0].x + pts[1].x) / 2,
				midY: (pts[0].y + pts[1].y) / 2,
				panX,
				panY
			};
			return;
		}
		if (activePointers.size === 1 && !interactive && zoom > 1) {
			panDrag = { id: event.pointerId, x: event.clientX, y: event.clientY, panX, panY };
			surface.setPointerCapture(event.pointerId);
			return;
		}
		if (gestureLock) return;
		pointer(event);
	};
	const onPointerMove = (event: PointerEvent) => {
		if (activePointers.has(event.pointerId)) {
			activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
		}
		if (pinch && activePointers.size >= 2) {
			const pts = Array.from(activePointers.values());
			const newDist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) || 1;
			const newMidX = (pts[0].x + pts[1].x) / 2;
			const newMidY = (pts[0].y + pts[1].y) / 2;
			panX = pinch.panX + (newMidX - pinch.midX);
			panY = pinch.panY + (newMidY - pinch.midY);
			setZoom(pinch.zoom * (newDist / pinch.dist));
			return;
		}
		if (panDrag && event.pointerId === panDrag.id && !interactive) {
			panX = panDrag.panX + (event.clientX - panDrag.x);
			panY = panDrag.panY + (event.clientY - panDrag.y);
			clampPan();
			return;
		}
		if (gestureLock) return;
		pointer(event);
	};
	const endPointer = (event: PointerEvent, cancelled: boolean) => {
		activePointers.delete(event.pointerId);
		if (activePointers.size < 2) {
			pinch = null;
		}
		if (panDrag?.id === event.pointerId) {
			panDrag = null;
		}
		const wasLocked = gestureLock;
		if (activePointers.size === 0) {
			gestureLock = false;
		}
		if (cancelled) {
			if (interactive && !wasLocked) release();
			return;
		}
		if (!wasLocked) {
			pointer(event);
		}
	};
	const clearPending = () => {
		cancelAnimationFrame(frame);
		frame = 0;
		pending = null;
	};
	const release = () => {
		clearPending();
		send({ type: 'release' });
	};
	let prevInteractive = interactive;
	$: if (prevInteractive && !interactive) {
		prevInteractive = false;
		release();
	} else if (!prevInteractive && interactive) {
		prevInteractive = true;
	}
	const key = (event: KeyboardEvent, down: boolean) => {
		if (!interactive) return;
		if (clipboardEnabled && isPasteShortcut(event)) {
			if (down) {
				flush();
				return;
			}
			return;
		}
		if (event.isComposing) return;
		event.preventDefault();
		flush();
		send(buildRemoteKeyPayload(event, down));
		if (down && event.metaKey && !/^(Meta|Shift|Control|Alt)/.test(event.code))
			send(buildRemoteKeyPayload(event, false));
	};
	const handleTouchInput = (event: Event) => {
		const inputEvent = event as InputEvent;
		if (!interactive || inputEvent.isComposing) return;
		const el = event.currentTarget as HTMLInputElement | null;
		if (!el) return;
		if (el.value) {
			send({ type: 'text', text: el.value });
			el.value = '';
		}
	};
	const handleTouchCompositionEnd = (event: CompositionEvent) => {
		if (interactive && event.data) {
			send({ type: 'text', text: event.data });
		}
		if (touchInput) {
			touchInput.value = '';
		}
	};
	const handleTouchKeydown = (event: KeyboardEvent) => {
		if (!interactive) return;
		if (['Backspace', 'Enter', 'Tab', 'Escape'].includes(event.key)) {
			event.preventDefault();
			send(buildRemoteKeyPayload(event, true));
			send(buildRemoteKeyPayload(event, false));
		}
	};
	onDestroy(() => {
		if (interactive) release();
		else clearPending();
	});
	let prevFocus: HTMLElement | null = null;
	const enter = () => {
		if (!interactive || document.activeElement === surface) return;
		prevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		surface.focus({ preventScroll: true });
	};
	const leave = (event: PointerEvent) => {
		if (!interactive || event.buttons !== 0 || document.activeElement !== surface) return;
		surface.blur();
		prevFocus?.focus({ preventScroll: true });
		prevFocus = null;
	};
</script>

<svelte:window on:blur={() => { if (interactive) release(); }} />

<div
	bind:this={surface}
	class="flex h-full w-full touch-none items-center justify-center overflow-hidden outline-none {hideCursor && interactive
		? '[&_canvas]:cursor-none'
		: ''}"
	role="application"
	aria-label="Desktop screen"
	tabindex={interactive ? 0 : -1}
	on:pointerdown={onPointerDown}
	on:pointermove={onPointerMove}
	on:pointerup={(event) => endPointer(event, false)}
	on:pointerenter={enter}
	on:pointerleave={leave}
	on:pointercancel={(event) => endPointer(event, true)}
	on:blur={() => { if (interactive) release(); }}
	on:keydown={(event) => key(event, true)}
	on:keyup={(event) => key(event, false)}
	on:compositionend={(event) => {
		if (interactive && event.data) {
			send({ type: 'text', text: event.data });
		}
	}}
	on:contextmenu={(event) => { if (interactive) event.preventDefault(); }}
	on:paste={(event) => {
		event.preventDefault();
		event.stopPropagation();
		if (!interactive || !clipboardEnabled) return;
		const text = event.clipboardData?.getData('text/plain') ?? '';
		if (text) {
			send({ type: 'paste', text });
		} else {
			send({
				type: 'key',
				code: 'ControlLeft',
				key: 'Control',
				down: true,
				ctrl: true,
				alt: false,
				shift: false,
				meta: false,
				altGraph: false
			});
			send({
				type: 'key',
				code: 'KeyV',
				key: 'v',
				down: true,
				ctrl: true,
				alt: false,
				shift: false,
				meta: false,
				altGraph: false
			});
			send({
				type: 'key',
				code: 'KeyV',
				key: 'v',
				down: false,
				ctrl: true,
				alt: false,
				shift: false,
				meta: false,
				altGraph: false
			});
			send({
				type: 'key',
				code: 'ControlLeft',
				key: 'Control',
				down: false,
				ctrl: false,
				alt: false,
				shift: false,
				meta: false,
				altGraph: false
			});
		}
	}}
	on:wheel={(event) => {
		if (event.ctrlKey || event.metaKey) {
			event.preventDefault();
			zoomBy(event.deltaY < 0 ? 0.25 : -0.25);
			return;
		}
		if (!interactive) return;
		event.preventDefault();
		const pos = position(event);
		if (!pos) return;
		const { canvas, box, mouse } = pos;
		const unit = [1, 16, box.height][event.deltaMode] * (canvas.width / box.width);
		flush();
		send({
			...mouse,
			scrollX: event.deltaX * unit,
			scrollY: event.deltaY * unit,
			deltaX: Math.sign(event.deltaX) * Math.ceil(Math.abs(event.deltaX) / 100),
			deltaY: Math.sign(event.deltaY) * Math.ceil(Math.abs(event.deltaY) / 100)
		});
	}}
>
	<div
		class="flex h-full w-full items-center justify-center origin-center will-change-transform"
		style="transform: translate({panX}px, {panY}px) scale({zoom});"
	>
		<FrameCanvas bind:this={frames} />
	</div>
	<input
		bind:this={touchInput}
		type="text"
		autocomplete="off"
		autocapitalize="off"
		autocorrect="off"
		spellcheck="false"
		tabindex="-1"
		aria-hidden="true"
		class="sr-only"
		on:input={handleTouchInput}
		on:compositionend={handleTouchCompositionEnd}
		on:keydown={handleTouchKeydown}
	/>
</div>
