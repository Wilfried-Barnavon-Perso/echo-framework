// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.68.24.1

export type EchoPlacement = 'top' | 'bottom' | 'left' | 'right';
export type EchoAlign = 'start' | 'end' | 'center';

export type EchoRectLike = {
	top: number;
	bottom: number;
	left: number;
	right: number;
	width: number;
	height: number;
};

export type EchoSizeLike = {
	width: number;
	height: number;
};

export type EchoFloatingOptions = {
	placement?: EchoPlacement;
	align?: EchoAlign;
	offset?: number;
	padding?: number;
	zIndex?: number;
};

export const ECHO_DROPDOWN_CTX_KEY = 'echo:dropdown-context';

export interface EchoDropdownContext {
	registerContentElement: (el: HTMLElement) => () => void;
	notifyItemSelected: () => void;
}

function resolvePortalTarget(target: HTMLElement | string): HTMLElement | null {
	if (typeof document === 'undefined') {
		return null;
	}
	if (typeof target === 'string') {
		return document.querySelector<HTMLElement>(target) ?? document.body ?? null;
	}
	return target ?? document.body ?? null;
}

export function echoPortal(node: HTMLElement, target: HTMLElement | string = 'body') {
	if (typeof document === 'undefined') {
		return {
			update() {},
			destroy() {}
		};
	}

	function mount(nextTarget: HTMLElement | string): void {
		const targetEl = resolvePortalTarget(nextTarget);
		if (targetEl && node.parentNode !== targetEl) {
			targetEl.appendChild(node);
		}
	}

	mount(target);

	return {
		update(nextTarget: HTMLElement | string = 'body') {
			mount(nextTarget);
		},
		destroy() {
			if (node.parentNode) {
				node.parentNode.removeChild(node);
			}
		}
	};
}

type EscapeEntry = {
	id: number;
	onEscape: () => void;
};

const _escapeStack: EscapeEntry[] = [];
let _nextEscapeId = 1;
let _escapeListenerAttached = false;

function _onCaptureKeydown(event: KeyboardEvent): void {
	if (event.key !== 'Escape' || event.defaultPrevented || _escapeStack.length === 0) {
		return;
	}
	const top = _escapeStack[_escapeStack.length - 1];
	event.preventDefault();
	event.stopImmediatePropagation();
	top.onEscape();
}

function _syncEscapeListener(): void {
	if (typeof window === 'undefined') {
		return;
	}
	if (_escapeStack.length > 0 && !_escapeListenerAttached) {
		window.addEventListener('keydown', _onCaptureKeydown, true);
		_escapeListenerAttached = true;
	} else if (_escapeStack.length === 0 && _escapeListenerAttached) {
		window.removeEventListener('keydown', _onCaptureKeydown, true);
		_escapeListenerAttached = false;
	}
}

export function registerEchoEscapeLayer(onEscape: () => void): () => void {
	const id = _nextEscapeId++;
	_escapeStack.push({ id, onEscape });
	_syncEscapeListener();

	let active = true;
	return () => {
		if (!active) {
			return;
		}
		active = false;
		const idx = _escapeStack.findIndex((entry) => entry.id === id);
		if (idx !== -1) {
			_escapeStack.splice(idx, 1);
		}
		_syncEscapeListener();
	};
}

export function getEchoEscapeStackDepth(): number {
	return _escapeStack.length;
}

let _scrollLockCount = 0;
let _savedBodyOverflow = '';

export function lockEchoBodyScroll(): () => void {
	if (typeof document === 'undefined' || !document.body) {
		return () => {};
	}

	if (_scrollLockCount === 0) {
		_savedBodyOverflow = document.body.style.overflow;
		document.body.style.overflow = 'hidden';
	}
	_scrollLockCount += 1;

	let released = false;
	return () => {
		if (released) {
			return;
		}
		released = true;
		if (_scrollLockCount <= 0) {
			return;
		}
		_scrollLockCount -= 1;
		if (_scrollLockCount === 0 && typeof document !== 'undefined' && document.body) {
			document.body.style.overflow = _savedBodyOverflow;
			_savedBodyOverflow = '';
		}
	};
}

export function getEchoBodyScrollLockCount(): number {
	return _scrollLockCount;
}

function clamp(value: number, min: number, max: number): number {
	return Math.min(Math.max(value, min), max);
}

function safeNum(value: number, fallback = 0): number {
	return Number.isFinite(value) ? value : fallback;
}

export function computeFloatingPosition(
	anchorRect: EchoRectLike,
	floatingSize: EchoSizeLike,
	viewport: EchoSizeLike,
	options: EchoFloatingOptions = {}
): { top: number; left: number; placement: EchoPlacement } {
	const requested: EchoPlacement = options.placement ?? 'bottom';
	const align: EchoAlign = options.align ?? 'start';
	const offset = safeNum(options.offset ?? 4, 4);
	const padding = safeNum(options.padding ?? 8, 8);

	const aTop = safeNum(anchorRect.top);
	const aBottom = safeNum(anchorRect.bottom);
	const aLeft = safeNum(anchorRect.left);
	const aRight = safeNum(anchorRect.right);
	const aWidth = safeNum(anchorRect.width, Math.max(0, aRight - aLeft));
	const aHeight = safeNum(anchorRect.height, Math.max(0, aBottom - aTop));

	const fWidth = Math.max(0, safeNum(floatingSize.width));
	const fHeight = Math.max(0, safeNum(floatingSize.height));

	const vWidth = Math.max(0, safeNum(viewport.width));
	const vHeight = Math.max(0, safeNum(viewport.height));

	let placement: EchoPlacement = requested;
	let top = 0;
	let left = 0;

	if (requested === 'bottom' || requested === 'top') {
		const spaceBelow = vHeight - aBottom;
		const spaceAbove = aTop;
		const required = fHeight + offset + padding;

		if (requested === 'bottom' && spaceBelow < required && spaceAbove > spaceBelow) {
			placement = 'top';
		} else if (requested === 'top' && spaceAbove < required && spaceBelow > spaceAbove) {
			placement = 'bottom';
		}

		top = placement === 'bottom' ? aBottom + offset : aTop - fHeight - offset;

		if (align === 'start') {
			left = aLeft;
		} else if (align === 'end') {
			left = aRight - fWidth;
		} else {
			left = aLeft + (aWidth - fWidth) / 2;
		}
	} else {
		const spaceRight = vWidth - aRight;
		const spaceLeft = aLeft;
		const required = fWidth + offset + padding;

		if (requested === 'right' && spaceRight < required && spaceLeft > spaceRight) {
			placement = 'left';
		} else if (requested === 'left' && spaceLeft < required && spaceRight > spaceLeft) {
			placement = 'right';
		}

		left = placement === 'right' ? aRight + offset : aLeft - fWidth - offset;

		if (align === 'start') {
			top = aTop;
		} else if (align === 'end') {
			top = aBottom - fHeight;
		} else {
			top = aTop + (aHeight - fHeight) / 2;
		}
	}

	const maxLeft = Math.max(padding, vWidth - fWidth - padding);
	const maxTop = Math.max(padding, vHeight - fHeight - padding);

	return {
		top: clamp(top, padding, maxTop),
		left: clamp(left, padding, maxLeft),
		placement
	};
}

export function positionFloatingElement(
	anchorEl: HTMLElement | null | undefined,
	floatingEl: HTMLElement | null | undefined,
	options: EchoFloatingOptions = {}
): void {
	if (!anchorEl || !floatingEl || typeof window === 'undefined') {
		return;
	}
	const anchorRect = anchorEl.getBoundingClientRect();
	const floatingRect = floatingEl.getBoundingClientRect();
	const pos = computeFloatingPosition(
		anchorRect,
		{ width: floatingRect.width, height: floatingRect.height },
		{ width: window.innerWidth, height: window.innerHeight },
		options
	);
	floatingEl.style.position = 'fixed';
	floatingEl.style.top = `${pos.top}px`;
	floatingEl.style.left = `${pos.left}px`;
	if (options.zIndex !== undefined) {
		floatingEl.style.zIndex = String(options.zIndex);
	}
}
