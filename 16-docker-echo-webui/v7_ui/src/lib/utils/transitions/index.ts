// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { cubicOut } from 'svelte/easing';
import type { TransitionConfig } from 'svelte/transition';

type FlyAndScaleParams = {
	y?: number;
	start?: number;
	duration?: number;
};

const DEFAULT_PARAMS = { y: -8, start: 0.95, duration: 200 };

const scaleConversion = (
	value: number,
	[minA, maxA]: [number, number],
	[minB, maxB]: [number, number]
): number => ((value - minA) / (maxA - minA)) * (maxB - minB) + minB;

export const flyAndScale = (node: Element, params?: FlyAndScaleParams): TransitionConfig => {
	const transform = getComputedStyle(node).transform;
	const baseTransform = transform === 'none' ? '' : `${transform} `;
	const merged = { ...DEFAULT_PARAMS, ...params };

	return {
		duration: merged.duration,
		delay: 0,
		easing: cubicOut,
		css: (t) => {
			const y = scaleConversion(t, [0, 1], [merged.y, 0]);
			const scale = scaleConversion(t, [0, 1], [merged.start, 1]);
			return `transform:${baseTransform}translate3d(0, ${y}px, 0) scale(${scale});opacity:${t};`;
		}
	};
};
