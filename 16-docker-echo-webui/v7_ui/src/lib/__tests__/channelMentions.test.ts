// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Node } from '@tiptap/pm/model';
import { user } from '$lib/stores';

vi.mock('$lib/stores/echo', async () => {
	const { writable } = await import('svelte/store');
	return {
		echoActiveChannelStates: writable<Record<string, unknown>>({})
	};
});

import { echoActiveChannelStates } from '$lib/stores/echo';
import {
	buildChannelMentionUsers,
	getChannelMentionCandidates,
	getMentionUserQueries,
	mentionAttributes,
	normalizeMentionText
} from '$lib/utils/channelMentions';

function createFakeDoc(text: string): Node {
	return {
		descendants(callback: (node: unknown, pos: number) => boolean | void) {
			callback(
				{
					type: { spec: { code: false } },
					isTextblock: true,
					forEach(cb: (child: unknown) => void) {
						cb({
							type: { name: 'text' },
							isText: true,
							marks: [],
							text,
							nodeSize: text.length
						});
					}
				},
				0
			);
		}
	} as unknown as Node;
}

describe('channelMentions', () => {
	beforeEach(() => {
		user.set({ id: 'u-me', name: 'Me', role: 'user' });
		echoActiveChannelStates.set({});
	});

	it('normalizes accented text via NFD', () => {
		expect(normalizeMentionText('Écho Àéîôù')).toBe('echo aeiou');
	});

	it('formats user, model, and channel mention attributes', () => {
		expect(mentionAttributes({ type: 'user', id: 'u1', label: 'Alice' })).toEqual({
			id: 'U:u1|Alice',
			label: 'Alice',
			mentionSuggestionChar: '@'
		});
		expect(mentionAttributes({ type: 'model', id: 'echo_orchestrator', label: 'Écho #0' })).toEqual({
			id: 'M:echo_orchestrator|Écho #0',
			label: 'Écho #0',
			mentionSuggestionChar: '@'
		});
		expect(mentionAttributes({ type: 'channel', id: 'c1', label: 'general' })).toEqual({
			id: 'C:c1|general',
			label: 'general',
			mentionSuggestionChar: '#'
		});
	});

	it('extracts @user queries while ignoring already-encoded tokens', () => {
		const doc = createFakeDoc('Ping @Alice and @bob, skip <@U:u3|Charlie>');
		expect(getMentionUserQueries(doc)).toEqual(['alice', 'bob']);
	});

	it('returns Écho #0 and joined channel members when channel state is active', async () => {
		echoActiveChannelStates.set({
			'ch-1': {
				channel_id: 'ch-1',
				members: [
					{ user_id: 'u-me', name: 'Me', status: 'joined' },
					{ user_id: 'u-zoe', name: 'Zoe', status: 'joined' },
					{ user_id: 'u-adam', name: 'Adam', status: 'joined' },
					{ user_id: 'u-inv', name: 'Invited', status: 'invited' }
				]
			} as never
		});

		expect(
			buildChannelMentionUsers(
				[
					{ user_id: 'u-2', name: 'Bob', status: 'joined' },
					{ user_id: 'u-1', name: 'Alice', status: 'joined' },
					{ user_id: 'u-3', name: 'Ghost', status: 'left' }
				],
				'u-1'
			)
		).toEqual([{ type: 'user', id: 'u-2', label: 'Bob' }]);

		const candidates = await getChannelMentionCandidates('tok', 'ch-1', ['adam'], {
			users: true,
			models: [],
			channels: []
		});
		expect(candidates).toEqual([
			{ type: 'model', id: 'echo_orchestrator', label: 'Écho #0' },
			{ type: 'user', id: 'u-adam', label: 'Adam' },
			{ type: 'user', id: 'u-zoe', label: 'Zoe' }
		]);
	});

	it('falls back to injectable searchUsers outside active ECHO channels', async () => {
		const searchUsers = vi.fn().mockResolvedValue({
			users: [{ id: 'u-9', name: 'Nadia' }],
			total: 1
		});
		const candidates = await getChannelMentionCandidates('tok', 'other', ['nadia'], {
			users: true,
			models: [{ id: 'm1', name: 'Model 1' }, { id: 'm2', name: 'Direct', direct: true }],
			channels: [{ id: 'c1', name: 'team', type: 'group' }, { id: 'c2', name: 'dm', type: 'dm' }],
			searchUsers
		});
		expect(searchUsers).toHaveBeenCalledWith('tok', 'nadia', 'name', 'asc', 1);
		expect(candidates).toEqual([
			{ type: 'user', id: 'u-9', label: 'Nadia' },
			{ type: 'model', id: 'm1', label: 'Model 1' },
			{ type: 'channel', id: 'c1', label: 'team' }
		]);
	});
});
