// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import equal from 'fast-deep-equal';

export interface MessageSnapshot {
	id: unknown;
	role: unknown;
	content: unknown;
	done: unknown;
	timestamp: unknown;
	error: unknown;
	output: unknown;
	statusHistory: unknown;
	files: unknown;
	embeds: unknown;
	sources: unknown;
	followUps: unknown;
	usage: unknown;
	info: unknown;
	meta: unknown;
}

export interface MessageSyncTracker {
	snap: MessageSnapshot | null;
	streamingClone: Record<string, any> | null;
}

function captureSnapshot(source: Record<string, any>): MessageSnapshot {
	return {
		id: source.id,
		role: source.role,
		content: source.content,
		done: source.done,
		timestamp: source.timestamp,
		error: source.error,
		output: source.output,
		statusHistory: source.statusHistory,
		files: source.files,
		embeds: source.embeds,
		sources: source.sources,
		followUps: source.followUps,
		usage: source.usage,
		info: source.info,
		meta: source.meta
	};
}

function snapshotsMatch(a: MessageSnapshot | null, b: MessageSnapshot): boolean {
	if (!a) return false;
	return (
		a.id === b.id &&
		a.role === b.role &&
		a.content === b.content &&
		a.done === b.done &&
		a.timestamp === b.timestamp &&
		a.error === b.error &&
		a.output === b.output &&
		a.statusHistory === b.statusHistory &&
		a.files === b.files &&
		a.embeds === b.embeds &&
		a.sources === b.sources &&
		a.followUps === b.followUps &&
		a.usage === b.usage &&
		a.info === b.info &&
		a.meta === b.meta
	);
}

export function createMessageSyncTracker(initialSource: Record<string, any> | null | undefined): MessageSyncTracker {
	if (!initialSource || typeof initialSource !== 'object') {
		return { snap: null, streamingClone: null };
	}
	return {
		snap: captureSnapshot(initialSource),
		streamingClone: initialSource.done === false ? structuredClone(initialSource) : null
	};
}

export function syncClonedMessage<T extends Record<string, any>>(
	source: T | undefined | null,
	tracker: MessageSyncTracker
): T | null {
	if (!source || typeof source !== 'object') {
		return null;
	}
	const nextSnap = captureSnapshot(source);
	if (!snapshotsMatch(tracker.snap, nextSnap)) {
		tracker.snap = nextSnap;
		tracker.streamingClone = source.done === false ? structuredClone(source) : null;
		return structuredClone(source);
	}
	if (source.done === false && !equal(tracker.streamingClone, source)) {
		tracker.snap = nextSnap;
		tracker.streamingClone = structuredClone(source);
		return structuredClone(source);
	}
	if (source.done !== false) {
		tracker.streamingClone = null;
	}
	return null;
}
