// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export interface SidebarSelectionState {
	selectedIds: string[];
	anchorId: string | null;
}

export function createSelectionState(): SidebarSelectionState {
	return { selectedIds: [], anchorId: null };
}

export function isSelected(state: SidebarSelectionState, id: string): boolean {
	return state.selectedIds.includes(id);
}

export function toggleSelection(
	state: SidebarSelectionState,
	id: string
): SidebarSelectionState {
	if (!id) return state;
	const exists = state.selectedIds.includes(id);
	const selectedIds = exists
		? state.selectedIds.filter((entry) => entry !== id)
		: [...state.selectedIds, id];
	return {
		selectedIds,
		anchorId: id
	};
}

export function selectRange(
	state: SidebarSelectionState,
	orderedIds: string[],
	targetId: string,
	additive = false
): SidebarSelectionState {
	const targetIndex = orderedIds.indexOf(targetId);
	if (targetIndex === -1) {
		return state;
	}
	const anchorId = state.anchorId ?? targetId;
	const anchorIndex = orderedIds.indexOf(anchorId);
	if (anchorIndex === -1) {
		return {
			selectedIds: additive
				? Array.from(new Set([...state.selectedIds, targetId]))
				: [targetId],
			anchorId: targetId
		};
	}
	const start = Math.min(anchorIndex, targetIndex);
	const end = Math.max(anchorIndex, targetIndex);
	const slice = orderedIds.slice(start, end + 1);
	return {
		selectedIds: additive ? Array.from(new Set([...state.selectedIds, ...slice])) : slice,
		anchorId
	};
}

export function clearSelection(): SidebarSelectionState {
	return { selectedIds: [], anchorId: null };
}
