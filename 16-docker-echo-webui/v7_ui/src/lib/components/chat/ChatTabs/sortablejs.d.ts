// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

declare module 'sortablejs' {
	export interface SortableEvent {
		item: HTMLElement;
		from: HTMLElement;
		to: HTMLElement;
		oldIndex?: number;
		newIndex?: number;
		originalEvent?: Event;
	}

	export interface SortableOptions {
		animation?: number;
		direction?: 'horizontal' | 'vertical';
		draggable?: string;
		handle?: string;
		delay?: number;
		delayOnTouchOnly?: boolean;
		touchStartThreshold?: number;
		supportPointer?: boolean;
		fallbackOnBody?: boolean;
		ghostClass?: string;
		setData?: (dataTransfer: DataTransfer, dragEl: HTMLElement) => void;
		onStart?: (evt: SortableEvent) => void;
		onEnd?: (evt: SortableEvent) => void;
	}

	export default class Sortable {
		constructor(el: HTMLElement, options?: SortableOptions);
		destroy(): void;
	}
}
