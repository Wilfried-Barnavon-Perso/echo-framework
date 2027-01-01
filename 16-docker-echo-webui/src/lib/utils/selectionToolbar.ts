// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export interface SelectionRect {
	top: number;
	left: number;
	width: number;
	height: number;
	bottom: number;
	right: number;
}

export function getSelectedText(): string {
	if (typeof window === 'undefined' || typeof window.getSelection !== 'function') {
		return '';
	}
	return window.getSelection()?.toString().trim() ?? '';
}

export function getSelectionRect(container?: HTMLElement | null): SelectionRect | null {
	if (typeof window === 'undefined' || typeof window.getSelection !== 'function') {
		return null;
	}
	const selection = window.getSelection();
	if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
		return null;
	}
	const range = selection.getRangeAt(0);
	if (container && !container.contains(range.commonAncestorContainer)) {
		return null;
	}
	const rect = range.getBoundingClientRect();
	if (rect.width === 0 && rect.height === 0) {
		return null;
	}
	return {
		top: rect.top,
		left: rect.left,
		width: rect.width,
		height: rect.height,
		bottom: rect.bottom,
		right: rect.right
	};
}
