// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	appendChildToWindowedHistory,
	deleteMessageFromHistory,
	extractBranchMessages,
	findPendingAskUser,
	getBranchSiblingIds,
	getDeepestChildId,
	getDeepestTreeChildId,
	mergeFullMessageDetails,
	mergeWindowSlice,
	sanitizeHistory,
	type ChatHistory,
	type TreeIndex
} from '$lib/utils/windowedHistory';

describe('windowedHistory', () => {
	it('resolves branch siblings across windowed treeIndex boundaries', () => {
		const history: ChatHistory = {
			messages: {
				u1: { id: 'u1', parentId: null, childrenIds: ['a1'], role: 'user', content: 'Hi' },
				a1: { id: 'a1', parentId: 'u1', childrenIds: [], role: 'assistant', content: 'One' }
			},
			currentId: 'a1'
		};
		const treeIndex: TreeIndex = {
			u1: { parentId: null, childrenIds: ['a1', 'a2'], role: 'user' },
			a1: { parentId: 'u1', childrenIds: [], role: 'assistant' },
			a2: { parentId: 'u1', childrenIds: ['u2'], role: 'assistant' },
			u2: { parentId: 'a2', childrenIds: [], role: 'user' }
		};

		expect(getBranchSiblingIds(history, treeIndex, 'a1')).toEqual(['a1', 'a2']);
		expect(getDeepestChildId(history, 'u1')).toBe('a1');
		expect(getDeepestTreeChildId(history, treeIndex, 'u1')).toBe('u2');
	});

	it('appends children and deletes middle nodes by re-attaching grandchildren', () => {
		const base: ChatHistory = {
			messages: {
				u1: { id: 'u1', parentId: null, childrenIds: [], role: 'user', content: 'start' }
			},
			currentId: 'u1'
		};
		const r1 = appendChildToWindowedHistory(base, { u1: { parentId: null, childrenIds: [], role: 'user' } }, 'u1', {
			id: 'a1',
			role: 'assistant',
			content: 'mid'
		});
		const r2 = appendChildToWindowedHistory(r1.history, r1.treeIndex, 'a1', {
			id: 'u2',
			role: 'user',
			content: 'end'
		});
		expect(extractBranchMessages(r2.history).map((m) => m.id)).toEqual(['u1', 'a1', 'u2']);

		const del = deleteMessageFromHistory(r2.history, r2.treeIndex, 'a1');
		expect(del.history.messages.a1).toBeUndefined();
		expect(del.history.messages.u1.childrenIds).toEqual(['u2']);
		expect(del.history.messages.u2.parentId).toBe('u1');
		expect(del.treeIndex?.u1.childrenIds).toEqual(['u2']);
		expect(del.treeIndex?.u2.parentId).toBe('u1');
	});

	it('merges window slices without overwriting expanded messages and merges full details', () => {
		const history: ChatHistory = {
			messages: {
				m2: { id: 'm2', parentId: 'm1', childrenIds: [], role: 'assistant', content: 'full', _echoLazyDetails: false }
			},
			currentId: 'm2'
		};
		const merged = mergeWindowSlice(history, null, {
			messages: {
				m1: { id: 'm1', parentId: null, childrenIds: ['m2'], role: 'user', content: 'lazy', _echoLazyDetails: true },
				m2: { id: 'm2', parentId: 'm1', childrenIds: [], role: 'assistant', content: 'stub', _echoLazyDetails: true }
			},
			tree_index: {
				m1: { parentId: null, childrenIds: ['m2'], role: 'user' },
				m2: { parentId: 'm1', childrenIds: [], role: 'assistant' }
			}
		});
		expect(merged.history.messages.m2.content).toBe('full');
		expect(merged.history.messages.m1._echoLazyDetails).toBe(true);

		const expanded = mergeFullMessageDetails(merged.history, {
			m1: { id: 'm1', content: 'expanded-m1' }
		});
		expect(expanded.messages.m1.content).toBe('expanded-m1');
		expect(expanded.messages.m1._echoLazyDetails).toBe(false);
	});

	it('sanitizes broken history graphs and finds pending ask_user calls', () => {
		const broken: ChatHistory = {
			messages: {
				u1: { id: 'wrong', childrenIds: ['a1', 'missing'] } as any,
				a1: {
					id: 'a1',
					parentId: 'u1',
					childrenIds: [],
					role: 'assistant',
					timestamp: 10,
					output: [
						{
							type: 'function_call',
							name: 'ask_user',
							call_id: 'call_1',
							status: 'pending',
							arguments: JSON.stringify({
								questions: [{ id: 'q1', header: 'Choice', question: 'Pick?', options: [{ label: 'A' }] }]
							})
						}
					]
				}
			},
			currentId: 'nonexistent'
		};
		sanitizeHistory(broken);
		expect(broken.messages.u1.id).toBe('u1');
		expect(broken.messages.u1.role).toBe('user');
		expect(broken.messages.u1.childrenIds).toEqual(['a1']);
		expect(broken.currentId).toBe('a1');

		const pending = findPendingAskUser(broken);
		expect(pending?.callId).toBe('call_1');
		expect(pending?.questions).toHaveLength(1);
	});
});
