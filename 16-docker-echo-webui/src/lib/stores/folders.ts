// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { writable } from 'svelte/store';
import {
	getFolders,
	getSharedFolders,
	type FolderDetail
} from '$lib/apis/folders';

export const folders = writable<FolderDetail[]>([]);
export const sharedFolders = writable<FolderDetail[]>([]);
export const folderUnreadCounts = writable<Record<string, number>>({});

export async function refreshFolders(token = ''): Promise<{
	folders: FolderDetail[];
	sharedFolders: FolderDetail[];
}> {
	const [own, shared] = await Promise.all([getFolders(token), getSharedFolders(token)]);
	const ownList = Array.isArray(own) ? own : [];
	const sharedList = Array.isArray(shared) ? shared : [];
	folders.set(ownList);
	sharedFolders.set(sharedList);
	updateFolderUnreadCounts([...ownList, ...sharedList]);
	return { folders: ownList, sharedFolders: sharedList };
}

export function updateFolderUnreadCounts(
	input: FolderDetail[] | Record<string, number>
): void {
	if (Array.isArray(input)) {
		const next: Record<string, number> = {};
		for (const item of input) {
			if (item?.id && typeof item.unread_count === 'number') {
				next[item.id] = Math.max(0, item.unread_count);
			}
		}
		folderUnreadCounts.set(next);
		return;
	}
	folderUnreadCounts.update((curr) => ({ ...curr, ...input }));
}

export function setFolderExpandedLocal(id: string, isExpanded: boolean): void {
	folders.update((list) =>
		list.map((folder) => (folder.id === id ? { ...folder, is_expanded: isExpanded } : folder))
	);
	sharedFolders.update((list) =>
		list.map((folder) => (folder.id === id ? { ...folder, is_expanded: isExpanded } : folder))
	);
}
