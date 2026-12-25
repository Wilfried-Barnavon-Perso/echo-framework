import { describe, expect, it, beforeEach } from 'vitest';
import {
	buildChannelMentionUsers,
	getChannelMentionCandidates,
	normalizeMentionText,
	type MentionItem
} from '$lib/utils/channelMentions';
import { user } from '$lib/stores';
import { echoActiveChannelStates } from '$lib/stores/echo';

const filterChannelMentions = (items: MentionItem[], query: string): MentionItem[] =>
	items.filter((u) => normalizeMentionText(u.label).includes(normalizeMentionText(query)));

describe('channelMentions — ECHO', () => {
	beforeEach(() => {
		user.set(undefined);
		echoActiveChannelStates.set({});
	});

	it('(a) buildChannelMentionUsers exclut excludeUserId, status !== joined, user_id vide, et trie par label', () => {
		const members = [
			{ user_id: 'u-self', name: 'Alice', status: 'joined' },
			{ user_id: 'u-zoe', name: 'Zoé', status: 'joined' },
			{ user_id: 'u-bob', name: 'Bob', status: 'joined' },
			{ user_id: 'u-pending', name: 'Charlie', status: 'invited' },
			{ user_id: 'u-left', name: 'David', status: 'left' },
			{ user_id: 'u-nostatus', name: 'Eve' },
			{ user_id: '', name: 'Ghost', status: 'joined' }
		];

		const res = buildChannelMentionUsers(members, 'u-self');
		expect(res).toEqual([
			{ type: 'user', id: 'u-bob', label: 'Bob' },
			{ type: 'user', id: 'u-zoe', label: 'Zoé' }
		]);

		expect(buildChannelMentionUsers(null, 'u-self')).toEqual([]);
		expect(buildChannelMentionUsers(undefined, null)).toEqual([]);
	});

	it('(b) normalizeMentionText("Écho #0") contient normalizeMentionText("echo") et ne contient pas "a"', () => {
		const normEcho = normalizeMentionText('Écho #0');
		expect(normEcho).toBe('echo #0');
		expect(normEcho.includes(normalizeMentionText('echo'))).toBe(true);
		expect(normEcho.includes(normalizeMentionText('ÉCHO'))).toBe(true);
		expect(normEcho.includes('a')).toBe(false);
		expect(normalizeMentionText('Âlïce à Paris')).toBe('alice a paris');
	});

	it('(c) query = "" garde Écho #0 en tête + humains filtrés sans utilisateur courant', async () => {
		user.set({ id: 'u-self', name: 'Moi' } as any);
		echoActiveChannelStates.set({
			'chan-1': {
				members: [
					{ user_id: 'u-self', name: 'Moi', status: 'joined' },
					{ user_id: 'aaa-uuid-1', name: 'Bob', status: 'joined' },
					{ user_id: 'u-2', name: 'Álvaro', status: 'joined' },
					{ user_id: 'u-3', name: 'Ânne', status: 'joined' },
					{ user_id: 'u-4', name: 'Camille', status: 'invited' }
				]
			} as any
		});

		const candidates = await getChannelMentionCandidates('tok', 'chan-1', [], {
			users: true,
			models: [],
			channels: []
		});

		expect(candidates[0]).toEqual({
			type: 'model',
			id: 'echo_orchestrator',
			label: 'Écho #0'
		});
		expect(candidates.map((c) => c.id)).toEqual([
			'echo_orchestrator',
			'u-2',
			'u-3',
			'aaa-uuid-1'
		]);

		const filteredEmpty = filterChannelMentions(candidates, '');
		expect(filteredEmpty).toEqual(candidates);
	});

	it('(d) query = "a" exclut Écho #0 et les UUID contenant "a", garde uniquement labels contenant a/à/â/á', () => {
		const items: MentionItem[] = [
			{ type: 'model', id: 'echo_orchestrator', label: 'Écho #0' },
			{ type: 'user', id: 'aaa-uuid-bob', label: 'Bob' },
			{ type: 'user', id: 'u-1', label: 'Alice' },
			{ type: 'user', id: 'u-2', label: 'Gàëlle' },
			{ type: 'user', id: 'u-3', label: 'Bâptiste' }
		];

		const filtered = filterChannelMentions(items, 'a');
		expect(filtered.map((i) => i.label)).toEqual(['Alice', 'Gàëlle', 'Bâptiste']);
		expect(filtered.some((i) => i.id === 'echo_orchestrator')).toBe(false);
		expect(filtered.some((i) => i.id === 'aaa-uuid-bob')).toBe(false);
	});
});
