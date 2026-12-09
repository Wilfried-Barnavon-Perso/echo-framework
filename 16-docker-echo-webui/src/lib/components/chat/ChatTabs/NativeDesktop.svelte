<script lang="ts">
	import { onDestroy } from 'svelte';
	import FrameCanvas from './FrameCanvas.svelte';
	export let send: (message: Record<string, unknown>) => void;
	export let interactive = true;
	export let hideCursor = false;
	let surface: HTMLDivElement;
	let frames: FrameCanvas;
	let pending: Record<string, unknown> | null = null;
	let frame = 0;
	export const draw = (packet: ArrayBuffer) => frames.draw(packet);
	export const supportsH264 = () => frames.supportsH264();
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
		if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'v') return;
		if (event.isComposing) return;
		event.preventDefault();
		flush();
		send({ type: 'key', code: event.code, down });
		if (down && event.metaKey && !/^(Meta|Shift|Control|Alt)/.test(event.code))
			send({ type: 'key', code: event.code, down: false });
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
		? '[&>canvas]:cursor-none'
		: ''}"
	role="application"
	aria-label="Desktop screen"
	tabindex={interactive ? 0 : -1}
	on:pointerdown={pointer}
	on:pointermove={pointer}
	on:pointerup={pointer}
	on:pointerenter={enter}
	on:pointerleave={leave}
	on:pointercancel={() => { if (interactive) release(); }}
	on:blur={() => { if (interactive) release(); }}
	on:keydown={(event) => key(event, true)}
	on:keyup={(event) => key(event, false)}
	on:contextmenu={(event) => { if (interactive) event.preventDefault(); }}
	on:paste={(event) => {
		if (!interactive) return;
		event.preventDefault();
		event.stopPropagation();
		send({ type: 'paste', text: event.clipboardData?.getData('text/plain') ?? '' });
	}}
	on:wheel={(event) => {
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
	<FrameCanvas bind:this={frames} />
</div>
