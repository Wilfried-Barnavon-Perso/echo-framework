// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	clearSelection,
	createSelectionState,
	isSelected,
	selectRange,
	toggleSelection
} from '$lib/utils/sidebarSelection';

describe('sidebarSelection pure helpers', () => {
	const order = ['a', 'b', 'c', 'd', 'e'];

	it('toggles individual items and updates anchor', () => {
		let state = createSelectionState();
		state = toggleSelection(state, 'b');
		expect(state).toEqual({ selectedIds: ['b'], anchorId: 'b' });
		expect(isSelected(state, 'b')).toBe(true);
		state = toggleSelection(state, 'd');
		expect(state.selectedIds).toEqual(['b', 'd']);
		state = toggleSelection(state, 'b');
		expect(state.selectedIds).toEqual(['d']);
		expect(isSelected(state, 'b')).toBe(false);
	});

	it('selects contiguous range with Shift+click in both directions', () => {
		let state = toggleSelection(createSelectionState(), 'b');
		state = selectRange(state, order, 'd');
		expect(state.selectedIds).toEqual(['b', 'c', 'd']);
		state = selectRange(state, order, 'a');
		expect(state.selectedIds).toEqual(['a', 'b']);
	});

	it('supports additive range and clearing', () => {
		let state = toggleSelection(createSelectionState(), 'a');
		state = toggleSelection(state, 'd');
		state = selectRange(state, order, 'e', true);
		expect(state.selectedIds).toEqual(['a', 'd', 'e']);
		state = clearSelection();
		expect(state).toEqual({ selectedIds: [], anchorId: null });
	});
});
