<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import FrameCanvas from './FrameCanvas.svelte';
	import { buildRemoteKeyPayload, isPasteShortcut } from '$lib/utils/remoteKeyboard';

	interface Props {
		send: (message: Record<string, unknown>) => void;
		interactive?: boolean;
		hideCursor?: boolean;
		clipboardEnabled?: boolean;
		onZoomChange?: ((zoom: number) => void) | null;
	}

	const MIN_ZOOM = 1;
	const MAX_ZOOM = 4;

	let {
		send,
		interactive = true,
		hideCursor = false,
		clipboardEnabled = false,
		onZoomChange = null
	}: Props = $props();

	let surface: HTMLDivElement | undefined = $state();
	let frames: FrameCanvas | undefined = $state();
	let touchInput: HTMLInputElement | null = $state(null);

	let pending: Record<string, unknown> | null = null;
	let frame = 0;
	let zoom = $state(1);
	let panX = $state(0);
	let panY = $state(0);
	let prevFocus: HTMLElement | null = null;
	let prevInteractive = true;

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

	function clampPan() {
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
	}

	function setZoom(next: number) {
		zoom = Math.round(Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, next)) * 100) / 100;
		clampPan();
		onZoomChange?.(zoom);
	}

	export function supportsH264(): boolean {
		return frames?.supportsH264() ?? false;
	}

	export async function draw(packet: ArrayBuffer): Promise<void> {
		await frames?.draw(packet);
	}

	export function zoomBy(delta: number): void {
		setZoom(zoom + delta);
	}

	export function resetZoom(): void {
		zoom = 1;
		panX = 0;
		panY = 0;
		onZoomChange?.(1);
	}

	export function openTouchKeyboard(): void {
		if (!interactive) return;
		touchInput?.focus({ preventScroll: true });
	}

	function clearPending() {
		if (frame) cancelAnimationFrame(frame);
		frame = 0;
		pending = null;
	}

	function flush() {
		if (frame) cancelAnimationFrame(frame);
		if (pending) send(pending);
		pending = null;
		frame = 0;
	}

	function release() {
		clearPending();
		send({ type: 'release' });
	}

	$effect(() => {
		if (prevInteractive && !interactive) {
			release();
		}
		prevInteractive = interactive;
	});

	function position(event: MouseEvent) {
		const canvas = surface?.querySelector('canvas');
		const box = canvas?.getBoundingClientRect();
		if (
			!canvas ||
			canvas.dataset.hasFrame !== '1' ||
			canvas.width <= 0 ||
			canvas.height <= 0 ||
			!box?.width ||
			!box.height
		) {
			return null;
		}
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
	}

	function handlePointer(event: PointerEvent) {
		if (!interactive || !surface) return;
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
	}

	function onPointerDown(event: PointerEvent) {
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
		if (activePointers.size === 1 && !interactive && zoom > 1 && surface) {
			panDrag = { id: event.pointerId, x: event.clientX, y: event.clientY, panX, panY };
			surface.setPointerCapture(event.pointerId);
			return;
		}
		if (gestureLock) return;
		handlePointer(event);
	}

	function onPointerMove(event: PointerEvent) {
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
		handlePointer(event);
	}

	function endPointer(event: PointerEvent, cancelled: boolean) {
		activePointers.delete(event.pointerId);
		if (activePointers.size < 2) pinch = null;
		if (panDrag?.id === event.pointerId) panDrag = null;
		const wasLocked = gestureLock;
		if (activePointers.size === 0) gestureLock = false;
		if (cancelled) {
			if (interactive && !wasLocked) release();
			return;
		}
		if (!wasLocked) handlePointer(event);
	}

	function handleKey(event: KeyboardEvent, down: boolean) {
		if (!interactive) return;
		if (clipboardEnabled && isPasteShortcut(event)) {
			if (down) flush();
			return;
		}
		if (event.isComposing) return;
		event.preventDefault();
		flush();
		send(buildRemoteKeyPayload(event, down));
		if (down && event.metaKey && !/^(Meta|Shift|Control|Alt)/.test(event.code)) {
			send(buildRemoteKeyPayload(event, false));
		}
	}

	function handlePaste(event: ClipboardEvent) {
		event.preventDefault();
		event.stopPropagation();
		if (!interactive || !clipboardEnabled) return;
		const text = event.clipboardData?.getData('text/plain') ?? '';
		if (text) {
			send({ type: 'paste', text });
			return;
		}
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

	function handleWheel(event: WheelEvent) {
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
	}

	function handleTouchInput(event: Event) {
		const inputEvent = event as InputEvent;
		if (!interactive || inputEvent.isComposing) return;
		const el = event.currentTarget as HTMLInputElement | null;
		if (!el?.value) return;
		send({ type: 'text', text: el.value });
		el.value = '';
	}

	function handleTouchCompositionEnd(event: CompositionEvent) {
		if (interactive && event.data) send({ type: 'text', text: event.data });
		if (touchInput) touchInput.value = '';
	}

	function handleTouchKeydown(event: KeyboardEvent) {
		if (!interactive) return;
		if (['Backspace', 'Enter', 'Tab', 'Escape'].includes(event.key)) {
			event.preventDefault();
			send(buildRemoteKeyPayload(event, true));
			send(buildRemoteKeyPayload(event, false));
		}
	}

	function onPointerEnter() {
		if (!interactive || !surface || document.activeElement === surface) return;
		prevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		surface.focus({ preventScroll: true });
	}

	function onPointerLeave(event: PointerEvent) {
		if (!interactive || !surface || event.buttons !== 0 || document.activeElement !== surface) {
			return;
		}
		surface.blur();
		prevFocus?.focus({ preventScroll: true });
		prevFocus = null;
	}

	onDestroy(() => {
		if (interactive) release();
		else clearPending();
	});
</script>

<svelte:window
	onblur={() => {
		if (interactive) release();
	}}
/>

<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
<div
	bind:this={surface}
	class="flex h-full w-full touch-none items-center justify-center overflow-hidden outline-none {hideCursor &&
	interactive
		? '[&_canvas]:cursor-none'
		: ''}"
	role="application"
	aria-label="Desktop screen"
	tabindex={interactive ? 0 : -1}
	onpointerdown={onPointerDown}
	onpointermove={onPointerMove}
	onpointerup={(event) => endPointer(event, false)}
	onpointerenter={onPointerEnter}
	onpointerleave={onPointerLeave}
	onpointercancel={(event) => endPointer(event, true)}
	onblur={() => {
		if (interactive) release();
	}}
	onkeydown={(event) => handleKey(event, true)}
	onkeyup={(event) => handleKey(event, false)}
	oncompositionend={(event) => {
		if (interactive && event.data) send({ type: 'text', text: event.data });
	}}
	oncontextmenu={(event) => {
		if (interactive) event.preventDefault();
	}}
	onpaste={handlePaste}
	onwheel={handleWheel}
>
	<div
		class="flex h-full w-full items-center justify-center origin-center will-change-transform"
		style="transform: translate({panX}px, {panY}px) scale({zoom});"
	>
		<FrameCanvas bind:this={frames} />
	</div>
	<input
		id="echo-lib-components-desktop-nativedesktop-1"
		name="echo-lib-components-desktop-nativedesktop-1"
		bind:this={touchInput}
		type="text"
		autocomplete="off"
		autocapitalize="off"
		autocorrect="off"
		spellcheck="false"
		tabindex="-1"
		aria-hidden="true"
		class="sr-only"
		oninput={handleTouchInput}
		oncompositionend={handleTouchCompositionEnd}
		onkeydown={handleTouchKeydown}
	/>
</div>
