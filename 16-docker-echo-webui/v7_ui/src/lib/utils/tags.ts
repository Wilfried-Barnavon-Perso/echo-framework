// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { TagItem } from '$lib/types';

export const normalizeTags = (tags: unknown): TagItem[] =>
	(Array.isArray(tags) ? tags : [])
		.map((tag) => {
			if (typeof tag === 'string') return tag;
			if (typeof tag === 'object' && tag !== null && 'name' in tag) {
				const name = (tag as { name?: unknown }).name;
				return typeof name === 'string' ? name : undefined;
			}
			return undefined;
		})
		.filter((name): name is string => typeof name === 'string' && name.trim() !== '')
		.map((name) => ({ name: name.trim() }));
